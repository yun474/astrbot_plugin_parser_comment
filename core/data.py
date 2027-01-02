import hashlib
from asyncio import Task
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

from .exception import DownloadLimitException


def repr_path_task(path_task: Path | Task[Path]) -> str:
    if isinstance(path_task, Path):
        return f"path={path_task.name}"
    else:
        return f"task={path_task.get_name()}, done={path_task.done()}"


@dataclass(repr=False, slots=True)
class MediaContent:
    path_task: Path | Task[Path]

    async def get_path(self) -> Path:
        if isinstance(self.path_task, Path):
            return self.path_task
        self.path_task = await self.path_task
        return self.path_task

    @property
    def failed(self) -> bool:
        """下载已失败且重试可能成功；超过大小、时长限制的不算"""
        task = self.path_task
        if isinstance(task, Path) or not task.done() or task.cancelled():
            return False
        exc = task.exception()
        return exc is not None and not isinstance(exc, DownloadLimitException)

    def __repr__(self) -> str:
        prefix = self.__class__.__name__
        return f"{prefix}({repr_path_task(self.path_task)})"


@dataclass(repr=False, slots=True)
class AudioContent(MediaContent):
    """音频内容"""

    duration: float = 0.0
    cover: Path | Task[Path] | None = None
    """专辑封面, 默认卡片里当封面显示"""

    async def get_cover_path(self) -> Path | None:
        if self.cover is None:
            return None
        if isinstance(self.cover, Path):
            return self.cover
        self.cover = await self.cover
        return self.cover


@dataclass(repr=False, slots=True)
class FileContent(MediaContent):
    """文件内容"""

    name: str | None = None
    """文件名"""


@dataclass(repr=False, slots=True)
class VideoContent(MediaContent):
    """视频内容"""

    cover: Path | Task[Path] | None = None
    """视频封面"""
    duration: float = 0.0
    """时长 单位: 秒"""

    async def get_cover_path(self) -> Path | None:
        if self.cover is None:
            return None
        if isinstance(self.cover, Path):
            return self.cover
        self.cover = await self.cover
        return self.cover

    @property
    def display_duration(self) -> str:
        minutes = int(self.duration) // 60
        seconds = int(self.duration) % 60
        return f"时长: {minutes}:{seconds:02d}"

    def __repr__(self) -> str:
        repr = f"VideoContent(path={repr_path_task(self.path_task)}"
        if self.cover is not None:
            repr += f", cover={repr_path_task(self.cover)}"
        return repr + ")"


@dataclass(repr=False, slots=True)
class ImageContent(MediaContent):
    """图片内容"""

    standalone: bool = False
    """评论区等卡片图, 始终单独发送, 不参与图集拼图"""


@dataclass(repr=False, slots=True, init=False)
class TextContent(MediaContent):
    """文本内容，用于把纯文本作为标准消息项参与发送/合并"""

    text: str

    def __init__(self, text: str):
        MediaContent.__init__(self, Path("."))
        self.text = text

    async def get_path(self) -> Path:
        raise RuntimeError("TextContent does not have a filesystem path")

    def __repr__(self) -> str:
        return f"TextContent(text={self.text})"


@dataclass(repr=False, slots=True)
class DynamicContent(MediaContent):
    """动态内容 视频格式 后续转 gif"""

    gif_path: Path | None = None


@dataclass(repr=False, slots=True)
class GraphicsContent(MediaContent):
    """图文内容 渲染时文字在前 图片在后"""

    text: str | None = None
    """图片前的文本内容"""
    alt: str | None = None
    """图片描述 渲染时居中显示"""

    def __repr__(self) -> str:
        repr = f"GraphicsContent(path={repr_path_task(self.path_task)}"
        if self.text:
            repr += f", text={self.text}"
        if self.alt:
            repr += f", alt={self.alt}"
        return repr + ")"


@dataclass(slots=True)
class Platform:
    """平台信息"""

    name: str
    """ 平台名称 """
    display_name: str
    """ 平台显示名称 """


@dataclass(repr=False, slots=True)
class Author:
    """作者信息"""

    name: str
    """作者名称"""
    avatar: Path | Task[Path] | None = None
    """作者头像 URL 或本地路径"""
    description: str | None = None
    """作者个性签名等"""

    async def get_avatar_path(self) -> Path | None:
        if self.avatar is None:
            return None
        if isinstance(self.avatar, Path):
            return self.avatar
        self.avatar = await self.avatar
        return self.avatar

    def __repr__(self) -> str:
        repr = f"Author(name={self.name}"
        if self.avatar:
            repr += f", avatar_{repr_path_task(self.avatar)}"
        if self.description:
            repr += f", description={self.description}"
        return repr + ")"


@dataclass(repr=False, slots=True)
class SendGroup:
    """通用发送分组。sender 按分组顺序执行，但不理解平台语义。"""

    contents: list[MediaContent] = field(default_factory=list)
    force_merge: bool | None = None
    render_card: bool | None = None
    preserve_order: bool | None = None


@dataclass(repr=False, slots=True)
class ParseResult:
    """完整的解析结果"""

    platform: Platform
    """平台信息"""
    author: Author | None = None
    """作者信息"""
    title: str | None = None
    """标题"""
    text: str | None = None
    """文本内容"""
    timestamp: int | None = None
    """发布时间戳, 秒"""
    url: str | None = None
    """来源链接"""
    contents: list[MediaContent] = field(default_factory=list)
    """媒体内容"""
    send_groups: list[SendGroup] = field(default_factory=list)
    """可选的发送分组；为空时沿用默认发送流程"""
    extra_groups: list[SendGroup] = field(default_factory=list)
    """正文之后追加发送的分组 (评论区、长文文件等)；发送失败不影响正文的兜底文字"""
    extra: dict[str, Any] = field(default_factory=dict)
    """额外信息"""
    repost: "ParseResult | None" = None
    """转发的内容"""
    card: Path | Task[Path] | None = None
    """解析器自带的预览卡片 (如 B站海报), 有则替代默认渲染的卡片"""
    native_translate: Callable[[int, str], Awaitable[str | None]] | None = None
    """平台自带的翻译, 见 core.translate.Native; 0 是标题, 1 是正文"""
    send_failed: bool = False
    """有媒体没能发出去, 由发送器标记"""
    _resource_id: str | None = field(init=False, repr=False)
    """资源 ID"""

    @property
    def header(self) -> str | None:
        """头信息 仅用于 default render"""
        header = self.platform.display_name
        if self.author:
            header += f" @{self.author.name}"
        if self.title:
            header += f" | {self.title}"
        return header

    @property
    def display_url(self) -> str | None:
        return f"链接: {self.url}" if self.url else None

    async def get_card_path(self) -> Path | None:
        if self.card is None or isinstance(self.card, Path):
            return self.card
        self.card = await self.card
        return self.card

    @property
    def repost_display_url(self) -> str | None:
        return f"原帖: {self.repost.url}" if self.repost and self.repost.url else None

    @property
    def extra_info(self) -> str | None:
        return self.extra.get("info")

    @property
    def video_contents(self) -> list[VideoContent]:
        return [cont for cont in self.contents if isinstance(cont, VideoContent)]

    @property
    def img_contents(self) -> list[ImageContent]:
        return [cont for cont in self.contents if isinstance(cont, ImageContent)]

    @property
    def audio_contents(self) -> list[AudioContent]:
        return [cont for cont in self.contents if isinstance(cont, AudioContent)]

    @property
    def file_contents(self) -> list[FileContent]:
        return [cont for cont in self.contents if isinstance(cont, FileContent)]

    @property
    def dynamic_contents(self) -> list[DynamicContent]:
        return [cont for cont in self.contents if isinstance(cont, DynamicContent)]

    @property
    def graphics_contents(self) -> list[GraphicsContent]:
        return [cont for cont in self.contents if isinstance(cont, GraphicsContent)]

    @property
    def text_contents(self) -> list[TextContent]:
        return [cont for cont in self.contents if isinstance(cont, TextContent)]

    @property
    async def cover_path(self) -> Path | None:
        """获取封面路径"""
        for cont in self.contents:
            if isinstance(cont, VideoContent) or (
                isinstance(cont, AudioContent) and cont.cover
            ):
                return await cont.get_cover_path()
        return None

    def formatted_datetime(self, fmt: str = "%Y-%m-%d %H:%M:%S") -> str | None:
        """格式化时间戳"""
        return (
            datetime.fromtimestamp(self.timestamp).strftime(fmt)
            if self.timestamp is not None
            else None
        )

    def __repr__(self) -> str:
        return (
            f"platform: {self.platform.display_name}, "
            f"timestamp: {self.timestamp}, "
            f"title: {self.title}, "
            f"text: {self.text}, "
            f"url: {self.url}, "
            f"author: {self.author}, "
            f"contents: {self.contents}, "
            f"extra: {self.extra}, "
            f"repost: <<<<<<<{self.repost}>>>>>>, "
            f"card: {repr_path_task(self.card) if self.card else 'None'}"
        )

    def __post_init__(self):
        object.__setattr__(self, "_resource_id", None)

    def has_failed_media(self) -> bool:
        """是否有媒体没发出去: 作品自身 (含转发内容) 下载失败, 或发送失败"""
        if self.send_failed:
            return True
        contents = [*self.contents, *(self.repost.contents if self.repost else ())]
        return any(content.failed for content in contents)

    def get_resource_id(self) -> str:
        """
        轻量、稳定、无 IO 的资源指纹
        用于判断是否为同一渲染输入
        """
        if self._resource_id is not None:
            return self._resource_id

        h = hashlib.blake2b(digest_size=8)

        def add(v: object | None):
            if v is not None:
                h.update(str(v).encode("utf-8"))
            h.update(b"|")

        add(self.platform.name)
        add(self.url)
        add(self.timestamp)
        if self.author:
            add(self.author.name)

        # ---------- 内容结构 ----------
        add(len(self.contents))
        for cont in self.contents:
            add(cont.__class__.__name__)

            # 子类补充（仍然是 O(1)）
            if isinstance(cont, VideoContent):
                add(cont.duration)
            elif isinstance(cont, AudioContent):
                add(cont.duration)
            elif isinstance(cont, FileContent):
                add(cont.name)
            elif isinstance(cont, GraphicsContent):
                add(cont.text)
                add(cont.alt)
            elif isinstance(cont, TextContent):
                add(cont.text)

        add(len(self.send_groups))
        for group in self.send_groups:
            add(group.force_merge)
            add(group.render_card)
            add(group.preserve_order)
            add(len(group.contents))
            for cont in group.contents:
                add(cont.__class__.__name__)
                if isinstance(cont, VideoContent):
                    add(cont.duration)
                elif isinstance(cont, AudioContent):
                    add(cont.duration)
                elif isinstance(cont, FileContent):
                    add(cont.name)
                elif isinstance(cont, GraphicsContent):
                    add(cont.text)
                    add(cont.alt)
                elif isinstance(cont, TextContent):
                    add(cont.text)

        # ---------- 转发 ----------
        if self.repost:
            add(self.repost.get_resource_id())

        self._resource_id = h.hexdigest()
        return self._resource_id


class ParseResultKwargs(TypedDict, total=False):
    title: str | None
    text: str | None
    contents: list[MediaContent]
    send_groups: list[SendGroup]
    timestamp: int | None
    url: str | None
    author: Author | None
    extra: dict[str, Any]
    repost: ParseResult | None
    card: Path | Task[Path] | None
