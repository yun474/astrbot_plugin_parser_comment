"""长文: 正文太长时, 聊天里只留开头, 全文整理成 Markdown 文件跟在后面发送"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path

from astrbot.api import logger

from .data import (
    FileContent,
    GraphicsContent,
    ImageContent,
    MediaContent,
    ParseResult,
    SendGroup,
    TextContent,
)

PREVIEW_CHARS = 400


def attach_long_text(cfg, result: ParseResult) -> None:
    """正文达到阈值时改写 result: 缩短展示的文字并追加全文文件"""
    threshold = int(cfg.long_text_threshold or 0)
    if threshold <= 0:
        return
    groups = result.send_groups or [SendGroup(contents=result.contents)]
    contents = [c for group in groups for c in group.contents]
    inline = sum(
        len(c.text or "")
        for c in contents
        if isinstance(c, (TextContent, GraphicsContent))
    )
    text = result.text or ""
    if inline + len(text) < threshold:
        return

    # 图文混排的正文在 contents 里, result.text 是末尾一段或摘要
    body = _join_contents(contents) if inline else text
    if inline and text and text not in body and not _is_excerpt(text, body):
        body += f"\n\n{text}"
    try:
        path = _write(cfg, result, body)
    except OSError as e:
        logger.warning(f"[长文] 全文文件写入失败, 照常发送原文: {e}")
        return

    tip = f"（全文约 {len(body)} 字，见附件）"
    if inline:
        _shorten(groups, tip)
        result.contents = [c for g in groups for c in g.contents]
    if len(text) > PREVIEW_CHARS or not inline:
        result.text = f"{text[:PREVIEW_CHARS].rstrip()}…\n\n{tip}"
    result.extra_groups.append(
        SendGroup([FileContent(path)], force_merge=False, render_card=False)
    )


def _is_excerpt(text: str, body: str) -> bool:
    """知乎的 text 是正文摘要, 空白和省略号与原文略有出入"""

    def squeeze(value: str) -> str:
        return re.sub(r"[\s…]+", "", value)

    return squeeze(text)[:60] in squeeze(body)


def _join_contents(contents: list[MediaContent]) -> str:
    """按原顺序拼出全文, 图片在聊天里发送, 文件里只标出位置"""
    parts: list[str] = []
    index = 0
    for content in contents:
        if isinstance(content, (TextContent, GraphicsContent)) and content.text:
            parts.append(content.text.strip())
        if isinstance(content, (ImageContent, GraphicsContent)):
            index += 1
            alt = getattr(content, "alt", None)
            parts.append(f"*［图 {index}{'：' + alt if alt else ''}］*")
    return "\n\n".join(parts)


def _shorten(groups: list[SendGroup], tip: str) -> None:
    """只留开头一段文字, 图片照发"""
    left = PREVIEW_CHARS
    for group in groups:
        shortened: list[MediaContent] = []
        for content in group.contents:
            text = getattr(content, "text", None)
            if text and left > 0:
                preview = text[:left]
                left -= len(text)
                if left <= 0:
                    preview = f"{preview.rstrip()}…\n\n{tip}"
                shortened.append(TextContent(preview))
            if isinstance(content, GraphicsContent):
                shortened.append(ImageContent(content.path_task))
            elif not isinstance(content, TextContent):
                shortened.append(content)
        group.contents = shortened


def _write(cfg, result: ParseResult, body: str) -> Path:
    title = result.title or f"{result.platform.display_name}长文"
    lines = [f"# {title}", ""]
    if result.author:
        lines.append(f"- 作者：{result.author.name}")
    lines.append(f"- 来源：{result.platform.display_name}")
    if result.timestamp:
        moment = datetime.fromtimestamp(result.timestamp, cfg.timezone)
        lines.append(f"- 发布：{moment:%Y-%m-%d %H:%M}")
    if result.url:
        lines.append(f"- 链接：{result.url}")
    page = "\n".join([*lines, "", "---", "", body, ""])

    name = re.sub(r'[\\/:*?"<>|\s]+', " ", title).strip(" .")[:40] or "长文"
    digest = hashlib.sha256(page.encode()).hexdigest()[:6]
    path = cfg.cache_dir / f"{name}_{digest}.md"
    path.write_text(page, encoding="utf-8")
    return path
