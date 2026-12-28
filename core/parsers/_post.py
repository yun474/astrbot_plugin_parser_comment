"""图文帖类平台共用: 拆正文、整理图片、按阅读顺序组装发送内容

发送端遇到图片时不会再发 result.title 和 result.text, 所以标题和正文要作为 TextContent 放进发送分组。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

from aiohttp import ClientConnectionError
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from ..data import (
    Author,
    MediaContent,
    ParseResult,
    SendGroup,
    TextContent,
    VideoContent,
)
from ..exception import ParseException

MAX_IMAGES = 50
"""单个帖子最多发送的图片数, 合并转发节点过多时 QQ 会拒收"""
MAX_TEXT = 1800
"""单段文字的长度上限"""
SUMMARY_CHARS = 200

_BLOCKS = frozenset(
    "address article blockquote dd div dl dt figcaption figure footer h1 h2 h3 h4 h5 h6 "
    "header hr li ol p pre section table tr ul".split()
)
_SKIPPED = frozenset(("script", "style", "noscript", "template", "button"))


@dataclass(slots=True)
class Picture:
    """正文里的一张图, 超出数量上限时不会下载"""

    url: str
    backups: tuple[str, ...] = ()


Part = str | Picture | MediaContent
Embed = Callable[[Tag], "Part | None"]


async def request_json(parser, url: str, *, method: str = "GET", **kwargs) -> dict:
    """请求 JSON 接口, 默认带上解析器自己的请求头"""
    kwargs.setdefault("headers", parser.headers)
    for attempt in range(2):
        try:
            async with parser.session.request(method, url, **kwargs) as resp:
                raw = await resp.read()
            break
        except ClientConnectionError:
            # 走代理时偶尔会被重置连接, 重试一次
            if attempt:
                raise
            await asyncio.sleep(0.5)
    if resp.status >= 400:
        raise ParseException(f"接口返回 HTTP {resp.status}")
    try:
        payload = json.loads(raw)
    except ValueError as e:
        raise ParseException("接口返回的不是有效数据，可能触发了风控") from e
    if not isinstance(payload, dict):
        raise ParseException("接口返回的数据格式不对")
    return payload


def image_key(url: str) -> str:
    """同一张图常带不同的缩放参数, 按路径去重"""
    return re.sub(r"^https?:", "", url.split("?", 1)[0])


def split_article(
    body: str | Tag,
    *,
    base_url: str = "",
    allow_image: Callable[[str], bool] | None = None,
    embed: Embed | None = None,
) -> list[Part]:
    """把正文 HTML 按阅读顺序拆成文字和图片

    Args:
        allow_image: 判断图片链接是否属于正文, 用来滤掉装饰图和外站图
        embed: 处理视频之类的嵌入标签, 返回 None 时按普通标签继续往下读
    """
    root = BeautifulSoup(body, "html.parser") if isinstance(body, str) else body
    parts: list[Part] = []
    buffer: list[str] = []
    seen: set[str] = set()

    def flush() -> None:
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", "".join(buffer))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        buffer.clear()
        if text:
            parts.append(text)

    def new_line() -> None:
        if buffer and not buffer[-1].endswith("\n"):
            buffer.append("\n")

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                if isinstance(child, Comment):
                    continue
                text = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", str(child))
                text = re.sub(r"\s+", " ", text)
                if text.strip() or (text and buffer and not buffer[-1].endswith("\n")):
                    buffer.append(text)
                continue
            if not isinstance(child, Tag) or child.name in _SKIPPED:
                continue
            style = re.sub(r"\s+", "", str(child.get("style") or "")).lower()
            if "display:none" in style:
                continue
            if child.name == "br":
                buffer.append("\n")
                continue
            if embed and (part := embed(child)) is not None:
                flush()
                parts.append(part)
                continue
            if child.name == "img":
                url = next(
                    (
                        str(child.get(name))
                        for name in ("data-src", "data-original", "src")
                        if child.get(name)
                    ),
                    "",
                )
                url = urljoin(base_url, url.strip())
                if (
                    url.startswith(("http://", "https://"))
                    and image_key(url) not in seen
                    and (allow_image is None or allow_image(url))
                ):
                    seen.add(image_key(url))
                    flush()
                    parts.append(Picture(url))
                continue
            block = child.name in _BLOCKS
            if block:
                new_line()
            walk(child)
            if block:
                new_line()

    walk(root)
    flush()
    return parts


def add_pictures(parts: list[Part], urls: Sequence[str | None]) -> None:
    """把正文里没出现过的图片补到末尾"""
    seen = {image_key(p.url) for p in parts if isinstance(p, Picture)}
    for url in urls:
        if url and image_key(url) not in seen:
            seen.add(image_key(url))
            parts.append(Picture(url))


def split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    """超长文字优先在换行处切开"""
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", limit // 2, limit)
        cut = cut if cut > 0 else limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    return [c for c in (*chunks, text) if c.strip()]


def build_post(
    parser,
    *,
    title: str,
    url: str,
    parts: Sequence[Part],
    author: str = "",
    avatar: str | None = None,
    timestamp: int | None = None,
    max_images: int = MAX_IMAGES,
) -> ParseResult:
    """组装图文帖: 头部信息、文字和图片按顺序放一组, 视频各自单独发送

    只有一条视频、配文又很短的帖子不加头部, 与其他平台的视频保持一致。
    """
    title = title.strip()
    texts = [p.strip() for p in parts if isinstance(p, str) and p.strip()]
    body = "\n".join(texts)
    media = [p for p in parts if not isinstance(p, str)]
    result = parser.result(
        title=title or None,
        text=body[:SUMMARY_CHARS] + ("…" if len(body) > SUMMARY_CHARS else "") or None,
        url=url,
        author=_author(parser, author, avatar),
        timestamp=timestamp,
    )
    if (
        len(media) == 1
        and isinstance(media[0], VideoContent)
        and len(body) <= SUMMARY_CHARS
    ):
        result.contents = media
        return result

    byline = [author]
    if timestamp:
        moment = datetime.fromtimestamp(timestamp, parser.cfg.timezone)
        byline.append(f"{moment:%Y-%m-%d %H:%M}")
    head = [
        f"【{parser.platform.display_name}】{title}",
        " · ".join(filter(None, byline)),
    ]
    ordered: list[MediaContent] = [TextContent("\n".join(filter(None, [*head, url])))]
    videos: list[MediaContent] = []
    pictures = 0
    for part in parts:
        if isinstance(part, str):
            ordered.extend(TextContent(chunk) for chunk in split_text(part.strip()))
        elif isinstance(part, Picture):
            pictures += 1
            if pictures <= max_images:
                ordered.extend(
                    parser.create_image_contents([(part.url, *part.backups)])
                )
        elif isinstance(part, VideoContent):
            videos.append(part)
        else:
            ordered.append(part)
    if pictures > max_images:
        ordered.append(
            TextContent(f"（其余 {pictures - max_images} 张图片请打开原文查看）")
        )
    # 视频不能和文字、图片混在同一条消息里
    result.send_groups = [
        SendGroup(ordered, render_card=False, preserve_order=True),
        *(SendGroup([v], force_merge=False, render_card=False) for v in videos),
    ]
    result.contents = [*ordered, *videos]
    return result


def _author(parser, name: str, avatar: str | None) -> Author | None:
    return parser.create_author(name, avatar) if name else None


def pick_video(streams: Sequence[dict[str, Any]], max_size: int) -> dict | None:
    """挑一档视频: 短边不超过 720 且体积合适的里面取最清晰的, 都不合适时取最小的

    streams 每项需要 url、width、height、size。
    """
    streams = [s for s in streams if s.get("url")]
    if not streams:
        return None

    def short_side(item: dict) -> int:
        return min(int(item.get("width") or 0), int(item.get("height") or 0))

    def size(item: dict) -> int:
        return int(item.get("size") or 0)

    fitting = [s for s in streams if short_side(s) <= 720 and size(s) <= max_size]
    if fitting:
        return max(fitting, key=lambda s: (short_side(s), size(s)))
    return min(streams, key=lambda s: (size(s), short_side(s)))
