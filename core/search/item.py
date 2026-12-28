from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class SearchItem:
    title: str
    url: str
    """能被现有解析器匹配的作品链接"""
    cover: str | None = None
    author: str = ""
    duration: str = ""
    stats: list[str] = field(default_factory=list)
    """播放、点赞等一行小字"""
    timestamp: int | None = None


def plain(text: Any) -> str:
    """去掉搜索接口给关键词加的高亮标签"""
    text = re.sub(r"<br\s*/?>", " ", str(text or ""))
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\s+", " ", text).strip()


def clock(seconds: float | None) -> str:
    """秒数 -> 1:02:03 / 2:03"""
    if not seconds:
        return ""
    minutes, second = divmod(int(seconds), 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour}:{minute:02}:{second:02}" if hour else f"{minute}:{second:02}"
