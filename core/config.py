from __future__ import annotations

import json
import zoneinfo
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from types import MappingProxyType, UnionType
from typing import Any, ClassVar, Union, get_args, get_origin, get_type_hints

from astrbot.api import logger
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.star.context import Context
from astrbot.core.star.star_tools import StarTools
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_path


def regroup(data: MutableMapping[str, Any], groups: dict[str, tuple[str, ...]]) -> bool:
    """把平铺的旧字段搬进分组, 返回是否有改动"""
    changed = False
    for group, keys in groups.items():
        if not isinstance(data.get(group), MutableMapping):
            data[group] = {}
            changed = True
        for key in keys:
            if key in data:
                data[group][key] = data.pop(key)
                changed = True
    return changed


class ConfigNode:
    """
    配置节点, 把 dict 变成强类型对象。

    规则：
    - schema 来自子类类型注解
    - 声明字段：读写，写回底层 dict
    - 未声明字段和下划线字段：仅挂载属性，不写回
    - 支持 ConfigNode 多层嵌套（lazy + cache）
    - ``_GROUPS`` 里的字段存放在对应分组的 dict 中，读写时仍用字段名
    """

    _GROUPS: ClassVar[dict[str, tuple[str, ...]]] = {}
    _SCHEMA_CACHE: dict[type, dict[str, type]] = {}
    _FIELDS_CACHE: dict[type, set[str]] = {}

    @classmethod
    def _schema(cls) -> dict[str, type]:
        return cls._SCHEMA_CACHE.setdefault(cls, get_type_hints(cls))

    @classmethod
    def _fields(cls) -> set[str]:
        return cls._FIELDS_CACHE.setdefault(
            cls,
            {k for k in cls._schema() if not k.startswith("_")},
        )

    def _holder(self, key: str) -> MutableMapping[str, Any]:
        """字段实际所在的 dict"""
        for group, keys in self._GROUPS.items():
            if key in keys:
                return self._data[group]
        return self._data

    @staticmethod
    def _is_optional(tp: type) -> bool:
        if get_origin(tp) in (Union, UnionType):
            return type(None) in get_args(tp)
        return False

    def __init__(self, data: MutableMapping[str, Any]):
        object.__setattr__(self, "_data", data)
        object.__setattr__(self, "_children", {})
        for key, tp in self._schema().items():
            if key.startswith("_"):
                continue
            if key in self._holder(key):
                continue
            if hasattr(self.__class__, key):
                continue
            if self._is_optional(tp):
                continue
            logger.warning(f"[config:{self.__class__.__name__}] 缺少字段: {key}")

    def __getattr__(self, key: str) -> Any:
        if key in self._fields():
            value = self._holder(key).get(key)
            tp = self._schema().get(key)

            if isinstance(tp, type) and issubclass(tp, ConfigNode):
                children: dict[str, ConfigNode] = self.__dict__["_children"]
                if key not in children:
                    if not isinstance(value, MutableMapping):
                        raise TypeError(
                            f"[config:{self.__class__.__name__}] "
                            f"字段 {key} 期望 dict，实际是 {type(value).__name__}"
                        )
                    children[key] = tp(value)
                return children[key]

            return value

        if key in self.__dict__:
            return self.__dict__[key]

        raise AttributeError(key)

    def __setattr__(self, key: str, value: Any) -> None:
        if key in self._fields():
            self._holder(key)[key] = value
            return
        object.__setattr__(self, key, value)

    def raw_data(self) -> Mapping[str, Any]:
        """
        底层配置 dict 的只读视图
        """
        return MappingProxyType(self._data)

    def save_config(self) -> None:
        """
        保存配置到磁盘（仅允许在根节点调用）
        """
        if not isinstance(self._data, AstrBotConfig):
            raise RuntimeError(
                f"{self.__class__.__name__}.save_config() 只能在根配置节点上调用"
            )
        self._data.save_config()


class ConfigNodeContainer:
    """
    配置节点容器, 把 list 的 dict 变成 dict 的对象集合。

    - nodes: list[dict[str, Any]]
    - item_cls 用于包装 dict 成强类型节点
    - key_name 作为属性名访问, 默认为 "__template_key"
    """

    def __init__(
        self,
        nodes: list[dict[str, Any]],
        item_cls: type[ConfigNode],
        key_name="__template_key",
    ):
        self._nodes: dict[str, ConfigNode] = {}
        for node in nodes:
            key = node.get(key_name)
            if not key:
                logger.warning(f"[node] 缺少 {key_name}，已跳过")
                continue
            if key in self._nodes:
                logger.warning(f"[node] {key} 重复配置，已覆盖")
            self._nodes[key] = item_cls(node)

    def __getattr__(self, name: str) -> ConfigNode:
        if name in self._nodes:
            return self._nodes[name]
        raise AttributeError(name)

    def __iter__(self):
        return iter(self._nodes.values())

    def keys(self):
        return self._nodes.keys()

    def items(self):
        return self._nodes.items()


# 腾讯富媒体接口限制: mp4 超过 30 MB 会降级成文件卡片, 任何文件硬上限 200 MB;
# 不支持分片上传的旧版 AstrBot 只能 base64 直传, 超过 10 MB 会被平台 413
QQ_OFFICIAL_VIDEO_SOFT_LIMIT_MB = 30
QQ_OFFICIAL_FILE_HARD_LIMIT_MB = 200
QQ_OFFICIAL_BASE64_LIMIT_MB = 10


def qq_official_chunked_upload_supported() -> bool:
    """当前 AstrBot 官方适配器是否支持分片上传 (4.27.3 起)"""
    try:
        from astrbot.core.platform.sources.qqofficial import (  # noqa: F401
            qqofficial_chunked_upload,
        )
    except ImportError:
        return False
    return True


def qq_official_force_chunked_upload() -> bool:
    """让官方适配器对本地视频 / 文件一律走分片上传

    腾讯富媒体接口已不再接受 base64 直传的视频 (返回 "上传URL错误"), 而适配器只对
    10 MB 以上的文件用分片上传, 这里把它的阈值改成 0。图片走的是另一条接口, 不受影响。
    """
    try:
        from astrbot.core.platform.sources.qqofficial import qqofficial_message_event
    except ImportError:
        return False
    if not hasattr(qqofficial_message_event, "QQOFFICIAL_CHUNKED_UPLOAD_THRESHOLD"):
        return False
    qqofficial_message_event.QQOFFICIAL_CHUNKED_UPLOAD_THRESHOLD = 0
    return True


# ================ 插件自定义配置 ==================


class ParserItem(ConfigNode):
    _GROUPS: ClassVar[dict[str, tuple[str, ...]]] = {
        "comment": (
            "comment_render_enable",
            "comment_limit",
            "comment_show_replies",
            "comment_merge_with_video",
            "comment_filter_text",
            "comment_filter_qr",
            "comment_qr_check_max",
        ),
        "gallery": (
            "live_photo_enable",
            "live_photo_merge_video",
            "gallery_merge_video",
        ),
        "translate": ("translate_platform", "translate_model"),
    }

    __template_key: str
    enable: bool
    use_proxy: bool
    cookies: str | None
    miniapp_parse_enable: bool | None
    show_body_text: bool | None
    video_send_mode: str | None
    video_codec_list: list | None
    video_quality: str | None
    live_photo_enable: bool | None
    live_photo_merge_video: bool | None
    gallery_merge_video: bool | None
    comment_render_enable: bool | None
    comment_limit: int | None
    comment_filter_text: bool | None
    comment_filter_qr: bool | None
    comment_qr_check_max: int | None
    comment_merge_with_video: bool | None
    comment_show_replies: bool | None
    poster_render_enable: bool | None
    translate_platform: bool | None
    """平台自带的翻译, 只有推特和油管有"""
    translate_model: bool | None
    nsfw: str | None

    @property
    def name(self) -> str:
        return self._data.get("__template_key")


class ParserConfig(ConfigNodeContainer):
    acfun: ParserItem
    bilibili: ParserItem
    douyin: ParserItem
    instagram: ParserItem
    kuaishou: ParserItem
    ncm: ParserItem
    nga: ParserItem
    tiktok: ParserItem
    twitter: ParserItem
    weibo: ParserItem
    xiaoheihe: ParserItem
    zhihu: ParserItem
    xhs: ParserItem
    youtube: ParserItem
    iwara: ParserItem
    shipinhao: ParserItem
    wechat_article: ParserItem
    miyoushe: ParserItem
    taptap: ParserItem
    steam: ParserItem
    pixiv: ParserItem
    lofter: ParserItem

    def __init__(self, nodes: list[dict[str, Any]]):
        super().__init__(nodes, item_cls=ParserItem)

    def platforms(self) -> list[str]:
        return list(self._nodes.keys())

    def enabled_platforms(self) -> list[str]:
        return [k for k, v in self._nodes.items() if getattr(v, "enable", True)]


class PluginConfig(ConfigNode):
    _GROUPS: ClassVar[dict[str, tuple[str, ...]]] = {
        "session": ("whitelist", "blacklist", "debounce_interval"),
        "mode": (
            "qq_official_mode",
            "qq_official_lowest_quality",
            "qq_official_video_max_mb",
            "llm_tool_mode",
            "image_merge_threshold",
        ),
        "sending": (
            "forward_threshold",
            "single_heavy_render_card",
            "audio_to_file",
            "long_text_threshold",
            "show_download_fail_tip",
        ),
        "network": (
            "proxy",
            "source_max_size",
            "source_max_minute",
            "download_retry_times",
            "download_timeout",
            "common_timeout",
        ),
        "search_translate": (
            "search_default_platform",
            "translate_enable",
            "translate_target",
            "translate_provider",
        ),
        "render_cache": ("render_engine", "clean_cron"),
    }

    whitelist: list[str]
    blacklist: list[str]

    qq_official_mode: bool
    qq_official_video_max_mb: int
    qq_official_lowest_quality: bool
    image_merge_threshold: int
    llm_tool_mode: bool
    render_engine: str
    search_default_platform: str
    long_text_threshold: int
    translate_enable: bool
    """旧版的全局翻译开关, 只用来迁移到各解析器"""
    translate_target: str
    translate_provider: str
    debounce_interval: int

    source_max_size: int
    source_max_minute: int

    audio_to_file: bool
    single_heavy_render_card: bool
    forward_threshold: int

    show_download_fail_tip: bool
    download_timeout: int
    download_retry_times: int
    common_timeout: int

    proxy: str | None

    clean_cron: str

    parsers_template: list[dict[str, Any]]

    _plugin_name = "astrbot_plugin_parser"
    _TRANSLATE_PLATFORMS: ClassVar[tuple[str, ...]] = (
        "twitter",
        "youtube",
        "tiktok",
        "instagram",
        "pixiv",
        "steam",
        "iwara",
    )

    def __init__(self, config: AstrBotConfig, context: Context):
        migrated = self._migrate(config)
        super().__init__(config)
        if migrated:
            self.save_config()
        self.context = context
        self.admins_id = self.context.get_config().get("admins_id", [])

        # ---------- 内置配置 ----------
        self.emoji_cdn = "https://cdn.jsdelivr.net/npm/emoji-datasource-facebook@14.0.0/img/facebook/64/"
        self.emoji_style = "FACEBOOK"  # 可选：APPLE、FACEBOOK、GOOGLE、TWITTER

        # ---------- 派生字段 ----------
        self.proxy = self.proxy or None
        self.max_duration = self.source_max_minute * 60
        self.max_size = self.source_max_size * 1024 * 1024
        # 官 Bot 模式: 视频体积受腾讯富媒体接口限制, 清晰度可强制最低档
        self.force_lowest_quality = bool(
            self.qq_official_mode and self.qq_official_lowest_quality
        )
        # 官 Bot 模式下可播放视频的体积上限, 超过的视频改为文件发送; None 表示不转文件
        self.video_file_threshold: int | None = None
        if self.qq_official_mode:
            mb = 1024 * 1024
            playable_mb = min(
                int(self.qq_official_video_max_mb), QQ_OFFICIAL_VIDEO_SOFT_LIMIT_MB
            )
            if qq_official_chunked_upload_supported():
                # 超过可播放上限的视频改为文件发送, 下载上限放宽到文件硬上限
                self.video_file_threshold = playable_mb * mb
                self.max_size = min(self.max_size, QQ_OFFICIAL_FILE_HARD_LIMIT_MB * mb)
            else:
                playable_mb = min(playable_mb, QQ_OFFICIAL_BASE64_LIMIT_MB)
                self.max_size = min(self.max_size, playable_mb * mb)
            logger.info(
                f"[官Bot] 可播放视频上限 {playable_mb} MB, "
                f"下载上限 {self.max_size // mb} MB, "
                f"超限转文件: {self.video_file_threshold is not None}, "
                f"强制最低清晰度: {self.force_lowest_quality}, "
                f"视频分片上传: {qq_official_force_chunked_upload()}"
            )
        # 挑清晰度时优先不超过的体积: 官 Bot 模式下尽量挑能直接播放的档位
        self.prefer_video_size = min(
            self.max_size, self.video_file_threshold or self.max_size
        )

        tz = context.get_config().get("timezone")
        self.timezone = (
            zoneinfo.ZoneInfo(tz) if tz else zoneinfo.ZoneInfo("Asia/Shanghai")
        )

        # ---------- 路径 ----------
        self.data_dir = StarTools.get_data_dir(self._plugin_name)
        self.plugin_dir = Path(get_astrbot_plugin_path()) / self._plugin_name
        self.cache_dir = self.data_dir / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_dir = self.data_dir / "cookies"
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        self.default_template_file = self.plugin_dir / "default_template.json"

        # ---------- Parser ----------
        if not self.parsers_template:
            self.parsers_template[:] = self.load_parser_template(
                self.default_template_file
            )
            self.save_config()

        self.parser = ParserConfig(self.parsers_template)

    @classmethod
    def _migrate(cls, config: AstrBotConfig) -> bool:
        """沿用旧版平铺的配置值, 返回是否有改动

        AstrBot 载入时会删掉 schema 里没有的顶层键, 所以旧键以隐藏项的形式留在
        schema 里, 靠 config_version 判断是否已经搬过。
        """
        changed = False
        if config.get("config_version", 0) < 1:
            for group, keys in cls._GROUPS.items():
                box = config.setdefault(group, {})
                box.update({key: config[key] for key in keys if key in config})
            config["config_version"] = 1
            changed = True
        if config["config_version"] < 2:
            # 拼图阈值的默认值从 4 改为 2, 没有手动调过的跟着换成新默认值
            if config["mode"].get("image_merge_threshold") == 4:
                config["mode"]["image_merge_threshold"] = 2
            config["config_version"] = 2
            changed = True
        items = config.get("parsers_template") or []
        for item in items:
            changed |= regroup(item, ParserItem._GROUPS)
        if config["config_version"] < 3:
            # 全局翻译开关拆到外语平台各自的设置里, 原来开着的继续用模型翻译
            if config["search_translate"].get("translate_enable"):
                for item in items:
                    if item.get("__template_key") in cls._TRANSLATE_PLATFORMS:
                        item["translate"]["translate_model"] = True
            config["config_version"] = 3
            changed = True
        return changed

    @staticmethod
    def load_parser_template(file: Path) -> list[dict[str, Any]]:
        try:
            with file.open(encoding="utf-8-sig") as f:
                template = json.loads(f.read())
                logger.info(f"[parser] 加载模板成功: {file}")
                return template
        except Exception as e:
            logger.error(f"[parser] 加载模板失败: {e}")
            return []

    def add_blacklist(self, umo: str):
        if umo not in self.blacklist:
            self.blacklist.append(umo)
            self.save_config()

    def remove_blacklist(self, umo: str):
        if umo in self.blacklist:
            self.blacklist.remove(umo)
            self.save_config()
