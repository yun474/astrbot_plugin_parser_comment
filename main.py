# main.py

import asyncio
import json
import re

from astrbot.api import logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star
from astrbot.core import AstrBotConfig
from astrbot.core.message.components import At, Image, Json, Plain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)

from .core import translate
from .core.api import ParserApi, provide
from .core.arbiter import ArbiterContext, EmojiLikeArbiter
from .core.clean import CacheCleaner
from .core.config import PluginConfig
from .core.data import ParseResult
from .core.debounce import DebounceAttempt, Debouncer
from .core.download import Downloader
from .core.exception import ParseException
from .core.long_text import attach_long_text
from .core.parsers import BaseParser, BilibiliParser
from .core.qr_login import SITES as LOGIN_SITES
from .core.qr_login import QrLogin
from .core.render import Renderer
from .core.search import ALIASES as PLATFORM_ALIASES
from .core.search import SearchItem
from .core.search import card as search_card
from .core.search.session import (
    MAX_PICKS,
    OFFICIAL_MAX_PICKS,
    SearchDesk,
    SearchSession,
)
from .core.sender import MessageSender
from .core.utils import extract_json_url


class ParserPlugin(Star):
    LLM_TOOL_NAME = "parse_media_link"
    LLM_SEARCH_TOOL_NAME = "search_media"

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.cfg = PluginConfig(config, context=context)
        # 渲染器
        self.renderer = Renderer(self.cfg)
        # 下载器
        self.downloader = Downloader(self.cfg)
        # 防抖器
        self.debouncer = Debouncer(self.cfg)
        # 仲裁器
        self.arbiter = EmojiLikeArbiter()
        # 消息发送器
        self.sender = MessageSender(self.cfg, self.renderer)
        # 缓存清理器
        self.cleaner = CacheCleaner(self.cfg)
        # 供其他插件调用的接口
        self.api = ParserApi(self)
        # 等待用户选择的搜索结果
        self.search_desk = SearchDesk()
        # 正在等待扫码的平台
        self._logging_in: set[str] = set()
        # 关键词 -> Parser 映射
        self.parser_map: dict[str, BaseParser] = {}
        # 关键词 -> 正则 列表
        self.key_pattern_list: list[tuple[str, re.Pattern[str]]] = []

    def _use_qq_official_mode(self, _event: AstrMessageEvent) -> bool:
        """适配模式由配置直接控制，避免平台名称差异让兼容逻辑失效。"""
        return bool(self.cfg.qq_official_mode)

    async def initialize(self):
        """加载、重载插件时触发"""
        # 加载渲染器资源
        await asyncio.to_thread(Renderer.load_resources)
        translate.setup(self.cfg, self.context)
        # 注册解析器
        self._register_parser()
        self._sync_llm_tool_state()
        if not provide(self.context, self.api):
            logger.debug("[parser] 当前 AstrBot 没有插件服务机制, 跳过接口登记")

    async def terminate(self):
        """插件卸载时触发"""
        # 先关最占内存的浏览器, 后面的清理出错也不会留下 Chromium
        await BaseParser.close_html_renderer()
        unique_parsers = set(self.parser_map.values())
        for parser in unique_parsers:
            await self._close_comments(parser)
        # 关下载器里的会话
        await self.downloader.close()
        # 关所有解析器里的会话 (去重后的实例)
        for parser in unique_parsers:
            await parser.close_session()
        # 关缓存清理器
        await self.cleaner.stop()

    @staticmethod
    async def _close_comments(parser: BaseParser) -> None:
        if service := getattr(parser, "comment_service", None):
            await service.image_cache.close()

    async def _reload_parser(self, old: BaseParser) -> None:
        """登录态变了, 用新配置重建解析器并替换掉旧的"""
        new = type(old)(self.cfg, self.downloader)
        for keyword, parser in self.parser_map.items():
            if parser is old:
                self.parser_map[keyword] = new
        await self._close_comments(old)
        await old.close_session()

    def _register_parser(self):
        """注册解析器（以 parser.enable 为唯一启用来源）"""
        # 所有 Parser 子类
        all_subclass = BaseParser.get_all_subclass()
        enabled_platforms = set(self.cfg.parser.enabled_platforms())

        enabled_classes: list[type[BaseParser]] = []
        enabled_names: list[str] = []
        for cls in all_subclass:
            platform_name = cls.platform.name

            if platform_name not in enabled_platforms:
                logger.debug(f"[parser] 平台未启用或未配置: {platform_name}")
                continue

            enabled_classes.append(cls)
            enabled_names.append(platform_name)

            # 一个平台一个 parser 实例
            parser = cls(self.cfg, self.downloader)

            # 关键词 → parser
            for keyword, _ in cls._key_patterns:
                self.parser_map[keyword] = parser

        logger.debug(f"启用平台: {'、'.join(enabled_names) if enabled_names else '无'}")

        # -------- 关键词-正则表（统一生成） --------
        patterns: list[tuple[str, re.Pattern[str]]] = []

        for cls in enabled_classes:
            for kw, pat in cls._key_patterns:
                patterns.append((kw, re.compile(pat) if isinstance(pat, str) else pat))

        # 长关键词优先，避免短词抢匹配
        patterns.sort(key=lambda x: -len(x[0]))

        self.key_pattern_list = patterns

        logger.debug(f"[parser] 关键词-正则对已生成: {[kw for kw, _ in patterns]}")

    def _get_parser_by_type(self, parser_type):
        for parser in self.parser_map.values():
            if isinstance(parser, parser_type):
                return parser
        raise ValueError(f"未找到类型为 {parser_type} 的 parser 实例")

    def _sync_llm_tool_state(self) -> None:
        """让工具是否暴露给 LLM 与模式开关保持一致。"""
        setter_name = (
            "activate_llm_tool" if self.cfg.llm_tool_mode else "deactivate_llm_tool"
        )
        setter = getattr(self.context, setter_name, None)
        if not callable(setter):
            logger.warning(f"[LLMTool] 当前 AstrBot 不支持 {setter_name}")
            return
        try:
            for name in (self.LLM_TOOL_NAME, self.LLM_SEARCH_TOOL_NAME):
                if not setter(name):
                    logger.warning(f"[LLMTool] 未找到工具: {name}")
        except Exception as e:
            logger.warning(f"[LLMTool] 同步工具状态失败: {e}")

    def _match_link(
        self, text: str, *, is_card: bool = False
    ) -> tuple[str, re.Match[str]] | None:
        """按与消息监听相同的规则查找解析器。"""
        for keyword, pattern in self.key_pattern_list:
            if keyword not in text:
                continue
            if searched := pattern.search(text):
                parser = self.parser_map[keyword]
                if (
                    isinstance(parser, BilibiliParser)
                    and (is_card or keyword == "[卡片消息]")
                    and not parser.mycfg.miniapp_parse_enable
                ):
                    return None
                return keyword, searched
        return None

    def _session_denied_reason(self, event: AstrMessageEvent) -> str | None:
        umo = event.unified_msg_origin
        if self.cfg.whitelist and umo not in self.cfg.whitelist:
            return "当前会话不在解析白名单中"
        if self.cfg.blacklist and umo in self.cfg.blacklist:
            return "当前会话已关闭解析"
        return None

    @staticmethod
    def _tool_result(success: bool, message: str, **extra) -> str:
        return json.dumps(
            {"success": success, "message": message, **extra},
            ensure_ascii=False,
        )

    @filter.llm_tool(name=LLM_TOOL_NAME)
    async def parse_media_link(self, event: AstrMessageEvent, link: str) -> str:
        """解析媒体链接，并将视频或图片直接发送到当前会话。

        Args:
            link(string): 用户要求解析的完整媒体链接
        """
        if not self.cfg.llm_tool_mode:
            return self._tool_result(False, "LLM 工具模式未开启")

        if denied_reason := self._session_denied_reason(event):
            return self._tool_result(False, denied_reason)

        text = str(link or "").strip()
        if not text:
            return self._tool_result(False, "未提供媒体链接")

        matched = self._match_link(text)
        if matched is None:
            return self._tool_result(False, "没有匹配到已启用的链接解析器")

        keyword, searched = matched
        matched_link = searched.group(0)
        umo = event.unified_msg_origin
        if self.debouncer.hit_link(umo, matched_link):
            return self._tool_result(False, "链接处于防抖时间内，未重复解析")

        try:
            with self.debouncer.attempt(umo, matched_link) as attempt:
                parse_res = await self.parser_map[keyword].parse(keyword, searched)
                resource_id = parse_res.get_resource_id()
                if self.debouncer.hit_resource(umo, resource_id):
                    attempt.succeeded = True
                    return self._tool_result(False, "资源处于防抖时间内，未重复发送")

                attempt.resource_id = resource_id
                sent = await self.send_result(
                    event, self.parser_map[keyword], parse_res, direct_media=True
                )
                attempt.succeeded = sent and not parse_res.has_failed_media()
            if not sent:
                return self._tool_result(
                    False,
                    "解析完成，但没有可发送的媒体或消息发送失败",
                    platform=parse_res.platform.display_name,
                )

            return self._tool_result(
                True,
                "解析成功，媒体已直接发送到当前会话",
                platform=parse_res.platform.display_name,
                title=parse_res.title or "",
                url=parse_res.url or matched_link,
            )
        except Exception as e:
            logger.warning(f"[LLMTool] 解析失败: link={matched_link}, error={e}")
            return self._tool_result(False, f"解析失败: {e}", url=matched_link)

    @filter.llm_tool(name=LLM_SEARCH_TOOL_NAME)
    async def search_media(
        self, event: AstrMessageEvent, keyword: str, platform: str = ""
    ) -> str:
        """在指定平台按关键词搜索作品，返回标题和链接。需要发送其中某个作品时，再用 parse_media_link 解析它的链接。

        Args:
            keyword(string): 搜索关键词
            platform(string): 平台名，如 B站、抖音、微博、油管，不确定时留空
        """
        if not self.cfg.llm_tool_mode:
            return self._tool_result(False, "LLM 工具模式未开启")
        if denied_reason := self._session_denied_reason(event):
            return self._tool_result(False, denied_reason)
        keyword = str(keyword or "").strip()
        if not keyword:
            return self._tool_result(False, "未提供搜索关键词")
        try:
            session = SearchSession(self.search_parser(platform), keyword)
            items = await session.show(1)
        except ParseException as e:
            return self._tool_result(False, e.message)
        return self._tool_result(
            True,
            f"共 {len(items)} 条结果",
            platform=session.parser.platform.display_name,
            results=[
                {
                    "title": item.title[:100],
                    "author": item.author,
                    "duration": item.duration,
                    "url": item.url,
                }
                for item in items
            ],
        )

    async def send_result(
        self,
        event: AstrMessageEvent,
        parser: BaseParser,
        result: ParseResult,
        *,
        direct_media: bool = False,
    ) -> bool:
        """翻译、整理长文后发送, 返回正文是否发出"""
        # 推特、油管等自带卡片的平台在卡片里翻译
        if getattr(parser, "card", None) is None:
            await translate.translate_result(result, parser.mycfg)
        attach_long_text(self.cfg, result)
        return await self.sender.send_parse_result(
            event, result, direct_media=direct_media
        )

    def search_parser(self, platform: str = "") -> BaseParser:
        """按平台名找到可搜索的解析器, 留空用默认平台"""
        name = str(platform or "").strip() or self.cfg.search_default_platform
        name = PLATFORM_ALIASES.get(name.lower())
        if name is None:
            raise ParseException(f"不支持搜索平台「{platform}」")
        for parser in self.parser_map.values():
            if parser.platform.name == name:
                return parser
        raise ParseException("该平台的解析没有启用，无法搜索")

    @filter.command(
        "找片",
        alias={
            "搜视频",
            *(f"{a}搜索" for a in PLATFORM_ALIASES),
            "B站搜索",
            "A站搜索",
            "NGA搜索",
            "TapTap搜索",
            "Steam搜索",
            "Pixiv搜索",
            "P站搜索",
            "LOFTER搜索",
        },
    )
    async def search_command(self, event: AstrMessageEvent):
        """搜索作品：找片 [平台] 关键词，或 B站搜索 关键词"""
        if self._session_denied_reason(event):
            return
        command, _, rest = event.message_str.strip().partition(" ")
        rest = rest.strip()
        platform = command.removesuffix("搜索") if command.endswith("搜索") else ""
        if not platform:
            head, _, tail = rest.partition(" ")
            if head.lower() in PLATFORM_ALIASES and tail.strip():
                platform, rest = head, tail.strip()
        event.stop_event()
        if not rest:
            await event.send(
                event.plain_result("用法：找片 [平台] 关键词，例如：找片 B站 猫咪")
            )
            return
        try:
            session = SearchSession(self.search_parser(platform), rest)
        except ParseException as e:
            await event.send(event.plain_result(e.message))
            return
        await self._show_search(event, session, 1)

    @staticmethod
    async def _send_tip(event: AstrMessageEvent, text: str) -> None:
        """处理前的提示, 发送失败不影响后续流程"""
        try:
            await event.send(event.plain_result(text))
        except Exception as e:
            logger.warning(f"提示消息发送失败: {e}")

    def _search_key(self, event: AstrMessageEvent) -> tuple[str, str]:
        return event.unified_msg_origin, event.get_sender_id()

    async def _show_search(
        self, event: AstrMessageEvent, session: SearchSession, page: int
    ) -> None:
        official = self._use_qq_official_mode(event)
        mention = official and not event.is_private_chat()
        if official:
            await self._send_tip(event, "正在搜索，稍等一下哦...")
        try:
            items = await session.show(page)
        except ParseException as e:
            if e.__cause__:
                logger.warning(f"[搜索] {e.message}: {e.__cause__!r}")
            await event.send(event.plain_result(e.message))
            return
        try:
            # 首次使用要下载浏览器, 不让用户一直等; 浏览器安装会在后台继续
            path = await asyncio.wait_for(
                search_card.render(session, items, mention=mention), 25
            )
            await event.send(event.chain_result([Image.fromFileSystem(str(path))]))
        except Exception as e:
            logger.warning(f"[搜索] 结果卡片发送失败，改发文字: {e!r}")
            await event.send(
                event.plain_result(search_card.as_text(session, items, mention=mention))
            )
        # 出图也要时间, 从发出去开始计时
        session.touch()
        self.search_desk.put(self._search_key(event), session)

    async def _handle_search_reply(self, event: AstrMessageEvent, text: str) -> bool:
        """处理搜索后的编号 / 翻页回复, 与搜索无关时返回 False"""
        key = self._search_key(event)
        matched = self.search_desk.match(key, text)
        if matched is None:
            return False
        event.stop_event()
        session, action = matched
        if isinstance(action, int):
            await self._show_search(event, session, action)
            return True
        official = self._use_qq_official_mode(event)
        limit = OFFICIAL_MAX_PICKS if official else MAX_PICKS
        extra = len(action) > limit
        tips = []
        if extra:
            tips.append(
                f"一次最多发 {limit} 条，先发前 {limit} 条，剩下的稍后再回复编号"
            )
        else:
            self.search_desk.drop(key)
        if official:
            tips.append("云云帮你发视频，稍等一下哦...")
        if tips:
            await self._send_tip(event, "\n".join(tips))
        for item in action[:limit]:
            await self._send_search_item(event, item)
        if extra:
            # 下载发送也要时间, 发完重新计时, 让剩下的还能接着选
            session.touch()
        return True

    async def _send_search_item(
        self, event: AstrMessageEvent, item: SearchItem
    ) -> None:
        link = self._match_link(item.url)
        if link is None:
            logger.warning(f"[搜索] 结果链接无法解析: {item.url}")
            return
        keyword, searched = link
        await self._parse_and_send(
            event,
            keyword,
            searched,
            DebounceAttempt(),
            direct_media=False,
            wanted=True,
        )

    @staticmethod
    def _card_text(chain: list) -> str | None:
        """分享卡片: OneBot 的 Json 段取出链接; 官 Bot 会把小程序卡片转成
        "[卡片消息] ..." 多行文本 (没有链接), 原样交给解析器按标题匹配"""
        for seg in chain:
            if isinstance(seg, Json) and (url := extract_json_url(seg.data)):
                logger.debug(f"解析Json组件: {url}")
                return url
            if isinstance(seg, Plain) and seg.text.lstrip().startswith("[卡片消息]"):
                return seg.text
        return None

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        """消息的统一入口"""
        umo = event.unified_msg_origin

        # 白名单
        if self.cfg.whitelist and umo not in self.cfg.whitelist:
            return

        # 黑名单
        if self.cfg.blacklist and umo in self.cfg.blacklist:
            return

        # 消息链
        chain = event.get_messages()
        if not chain:
            return

        if await self._handle_search_reply(event, event.message_str or ""):
            return

        seg1 = chain[0]
        card_text = self._card_text(chain)
        # LLM 工具模式只认工具调用, 但 LLM 看不见分享卡片, 所以卡片直接唤醒解析
        card_wakeup = bool(self.cfg.llm_tool_mode and card_text)
        if self.cfg.llm_tool_mode and not card_wakeup:
            return

        text = card_text or event.message_str
        if not text:
            return

        self_id = event.get_self_id()

        # 指定机制：专门@其他bot的消息不解析
        if isinstance(seg1, At) and str(seg1.qq) != self_id:
            return

        # 核心匹配逻辑 ：关键词 + 正则双重判定，汇集了所有解析器的正则对。
        matched = self._match_link(text, is_card=card_text is not None)
        if matched is None:
            return
        keyword, searched = matched
        logger.debug(f"匹配结果: {keyword}, {searched}")
        qq_official_mode = self._use_qq_official_mode(event)

        # 仲裁机制 (官 Bot 模式和卡片唤醒的 LLM 工具模式都不贴表情)
        if (
            not qq_official_mode
            and not card_wakeup
            and isinstance(event, AiocqhttpMessageEvent)
            and not event.is_private_chat()
        ):
            raw = event.message_obj.raw_message
            if not isinstance(raw, dict):
                logger.warning(f"Unexpected raw_message type: {type(raw)}")
                return
            is_win = await self.arbiter.compete(
                bot=event.bot,
                ctx=ArbiterContext(
                    message_id=int(raw["message_id"]),
                    msg_time=int(raw["time"]),
                    self_id=int(raw["self_id"]),
                ),
            )
            if not is_win:
                logger.debug("Bot在仲裁中输了, 跳过解析")
                return
            logger.debug("Bot在仲裁中胜出, 准备解析...")

        # 基于link防抖
        link = searched.group(0)
        if self.debouncer.hit_link(umo, link):
            logger.warning(f"[链接防抖] 链接 {link} 在防抖时间内，跳过解析")
            return

        if qq_official_mode and not card_wakeup:
            await self._send_tip(event, "云云帮你发视频，稍等一下哦...")

        # 解析并发送，失败时撤销防抖记录
        with self.debouncer.attempt(umo, link) as attempt:
            await self._parse_and_send(
                event, keyword, searched, attempt, direct_media=card_wakeup
            )

    async def _parse_and_send(
        self,
        event: AstrMessageEvent,
        keyword: str,
        searched: re.Match[str],
        attempt: DebounceAttempt,
        *,
        direct_media: bool,
        wanted: bool = False,
    ) -> None:
        """解析并发送

        Args:
            wanted: 用户主动选的内容, 不做资源防抖
        """
        umo = event.unified_msg_origin
        parser = self.parser_map[keyword]
        try:
            parse_res = await parser.parse(keyword, searched)
        except ParseException as e:
            cause = f" ({e.__cause__!r})" if e.__cause__ else ""
            logger.error(
                f"[{parser.platform.display_name}] 解析失败: {e.message}{cause} | link: {searched.group(0)}"
            )
            if self.cfg.show_download_fail_tip:
                await event.send(event.plain_result(f"解析失败: {e.message}"))
            return

        # 基于资源ID防抖
        resource_id = parse_res.get_resource_id()
        if not wanted and self.debouncer.hit_resource(umo, resource_id):
            logger.warning(f"[资源防抖] 资源 {resource_id} 在防抖时间内，跳过发送")
            attempt.succeeded = True
            return
        attempt.resource_id = resource_id

        # 发送 (卡片唤醒沿用 LLM 工具模式的直发媒体策略)
        sent = await self.send_result(
            event, parser, parse_res, direct_media=direct_media
        )
        attempt.succeeded = sent and not parse_res.has_failed_media()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("开启解析")
    async def open_parser(self, event: AstrMessageEvent):
        """开启当前会话的解析"""
        umo = event.unified_msg_origin
        self.cfg.remove_blacklist(umo)
        yield event.plain_result("当前会话的解析已开启")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("关闭解析")
    async def close_parser(self, event: AstrMessageEvent):
        """关闭当前会话的解析"""
        umo = event.unified_msg_origin
        self.cfg.add_blacklist(umo)
        yield event.plain_result("当前会话的解析已关闭")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("登录B站", alias={"blogin", "登录b站"})
    async def login_bilibili(self, event: AstrMessageEvent):
        """扫码登录B站"""
        parser: BilibiliParser = self._get_parser_by_type(BilibiliParser)  # type: ignore
        qrcode = await parser.login.login_with_qrcode()
        yield event.chain_result([Image.fromBytes(qrcode)])
        async for msg in parser.login.check_qr_state():
            yield event.plain_result(msg)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("扫码登录", alias={"平台登录"})
    async def login_platform(self, event: AstrMessageEvent):
        """扫码登录平台：扫码登录 抖音"""
        platform = event.message_str.strip().partition(" ")[2].strip().lower()
        name = PLATFORM_ALIASES.get(platform, platform)
        if name == "bilibili":
            async for result in self.login_bilibili(event):
                yield result
            return
        if name not in LOGIN_SITES:
            yield event.plain_result(
                "用法：扫码登录 平台名\n"
                "支持：B站、抖音、快手、小红书、微博、知乎、小黑盒、视频号、NGA"
            )
            return
        parser = next(
            (p for p in self.parser_map.values() if p.platform.name == name), None
        )
        if parser is None:
            yield event.plain_result("该平台的解析没有启用，请先在配置里启用")
            return
        if name in self._logging_in:
            yield event.plain_result("该平台已经在等待扫码了")
            return

        label = parser.platform.display_name
        self._logging_in.add(name)
        try:
            async with QrLogin(parser) as login:
                qrcode = await login.qrcode()
                yield event.chain_result(
                    [
                        Plain(
                            f"请用{login.site.app} App 扫码登录{label}，3 分钟内有效"
                        ),
                        Image.fromBytes(qrcode),
                    ]
                )
                parser.mycfg.cookies = await login.wait()
            self.cfg.save_config()
            await self._reload_parser(parser)
            logger.info(f"[扫码登录] {label}登录成功，Cookie 已写入配置")
            yield event.plain_result(f"{label}登录成功")
        except ParseException as e:
            if e.__cause__:
                logger.warning(f"[扫码登录] {label}: {e.__cause__!r}")
            yield event.plain_result(e.message)
        except Exception as e:
            logger.warning(f"[扫码登录] {label}登录失败: {e!r}")
            yield event.plain_result(f"{label}登录失败，请稍后重试")
        finally:
            self._logging_in.discard(name)
