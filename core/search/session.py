"""搜索结果的翻页与编号选择"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..exception import ParseException
from .item import SearchItem

if TYPE_CHECKING:
    from ..parsers.base import BaseParser

PAGE_SIZE = 10
WAIT_SECONDS = 120
"""发出结果后等待选择的时长, 翻页会重新计时"""
MAX_PAGE = 10
"""往后翻要逐页请求站点, 限制页数以免触发风控"""
MAX_PICKS = 3
"""一次最多选几条, 免得刷屏"""
OFFICIAL_MAX_PICKS = 2
"""官 Bot 对同一条消息最多回复 5 次: 等待提示 1 条, 每个作品通常 2 条"""

_PICK = re.compile(r"\d{1,2}(?:[\s,，、]+\d{1,2})*")
_JUMP = re.compile(r"(?:第\s*(\d{1,2})\s*页|页\s*(\d{1,2}))")


@dataclass
class SearchSession:
    parser: BaseParser
    keyword: str
    items: list[SearchItem] = field(default_factory=list)
    page: int = 0
    """当前展示的页码, 从 1 开始"""
    expires: float = 0.0
    _site_page: int = 0
    _exhausted: bool = False

    async def show(self, page: int) -> list[SearchItem]:
        """翻到指定页, 站点的一页不够时继续往后取"""
        from . import search

        if page < 1:
            raise ParseException("已经是第一页了")
        if page > MAX_PAGE:
            raise ParseException(f"最多翻到第 {MAX_PAGE} 页，换个关键词试试吧")
        while len(self.items) < page * PAGE_SIZE and not self._exhausted:
            try:
                fresh = await search(self.parser, self.keyword, self._site_page + 1)
            except ParseException:
                # 有的平台游客只能看第一页, 已经取到的照常展示
                if len(self.items) > (page - 1) * PAGE_SIZE:
                    break
                raise
            self._site_page += 1
            seen = {item.url for item in self.items}
            fresh = [item for item in fresh if item.url not in seen]
            self.items += fresh
            self._exhausted = not fresh
        shown = self.items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        if not shown:
            raise ParseException(
                "没有更多结果了" if self.items else f"没有搜到「{self.keyword}」"
            )
        self.page = page
        return shown

    def touch(self) -> None:
        self.expires = time.monotonic() + WAIT_SECONDS

    def hint(self, mention: bool) -> str:
        """结果下方的操作提示, mention: 官 Bot 在群里只收得到 @ 它的消息"""
        reply = "@我并回复" if mention else "回复"
        return f"{WAIT_SECONDS} 秒内{reply}编号即可解析，{reply}「下一页」继续翻"

    @property
    def first_index(self) -> int:
        """本页第一条的编号, 编号跨页连续"""
        return (self.page - 1) * PAGE_SIZE + 1


class SearchDesk:
    """按 (会话, 发送者) 记住各自的搜索, 群里互不干扰"""

    def __init__(self):
        self._sessions: dict[tuple[str, str], SearchSession] = {}

    def put(self, key: tuple[str, str], session: SearchSession) -> None:
        now = time.monotonic()
        self._sessions = {k: s for k, s in self._sessions.items() if s.expires > now}
        self._sessions[key] = session

    def drop(self, key: tuple[str, str]) -> None:
        self._sessions.pop(key, None)

    def match(
        self, key: tuple[str, str], text: str
    ) -> tuple[SearchSession, int | list[SearchItem]] | None:
        """把回复解释成翻页 (页码) 或选择 (条目列表); 与搜索无关的话返回 None"""
        session = self._sessions.get(key)
        if session is None or session.expires < time.monotonic():
            return None
        text = text.strip()
        if text == "下一页":
            return session, session.page + 1
        if text == "上一页":
            return session, session.page - 1
        if jump := _JUMP.fullmatch(text):
            return session, int(jump[1] or jump[2])
        if not _PICK.fullmatch(text):
            return None
        numbers = dict.fromkeys(int(n) for n in re.findall(r"\d+", text))
        picks = [session.items[n - 1] for n in numbers if 0 < n <= len(session.items)]
        # 编号对不上多半是在聊别的
        return (session, picks) if len(picks) == len(numbers) else None
