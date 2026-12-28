"""关键词搜索: 结果整理、翻页、编号选择"""

from __future__ import annotations

import asyncio
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs

pytest.importorskip("jinja2")


@pytest.fixture
def m(monkeypatch):
    install_stubs(monkeypatch)
    for name in [n for n in sys.modules if n.startswith("core.search")]:
        monkeypatch.delitem(sys.modules, name)
    return SimpleNamespace(
        search=importlib.import_module("core.search"),
        session=importlib.import_module("core.search.session"),
        sites=importlib.import_module("core.search.sites"),
        browser=importlib.import_module("core.search.browser"),
        exc=importlib.import_module("core.exception"),
    )


def make_session(m, monkeypatch, pages):
    """pages: 站点每一页的条数"""

    async def fake(parser, keyword, page):
        count = pages[page - 1] if page <= len(pages) else 0
        return [
            m.search.SearchItem(title=f"{page}-{i}", url=f"u{page}-{i}")
            for i in range(count)
        ]

    monkeypatch.setattr(m.search, "search", fake)
    return m.session.SearchSession(SimpleNamespace(), "猫")


def test_paging_spans_site_pages(m, monkeypatch):
    session = make_session(m, monkeypatch, [12, 5])

    async def run():
        assert len(await session.show(1)) == 10
        second = await session.show(2)
        assert [i.title for i in second][:3] == ["1-10", "1-11", "2-0"]
        assert (len(second), session.first_index) == (7, 11)
        for page in (3, 0):
            with pytest.raises(m.exc.ParseException):
                await session.show(page)
        assert session.page == 2  # 翻页失败留在原页

    asyncio.run(run())


def test_reply_matching(m, monkeypatch):
    session = make_session(m, monkeypatch, [5])
    asyncio.run(session.show(1))
    session.touch()
    desk = m.session.SearchDesk()
    key = ("group", "user")
    desk.put(key, session)

    assert desk.match(key, "下一页") == (session, 2)
    assert desk.match(key, "第3页") == desk.match(key, "页3") == (session, 3)
    assert [i.title for i in desk.match(key, " 2，1 2")[1]] == ["1-1", "1-0"]
    assert len(desk.match(key, "1 2 3 4")[1]) == m.session.MAX_PICKS
    # 别人的消息、超出范围的数字和普通聊天都不算选择
    assert desk.match(("group", "other"), "1") is None
    for text in ("9", "0", "666", "1个", "下一页吧"):
        assert desk.match(key, text) is None

    session.expires = 0
    assert desk.match(key, "1") is None


def test_browser_platform_needs_login(m):
    parser = SimpleNamespace(
        platform=SimpleNamespace(name="douyin", display_name="抖音"),
        cookiejar=SimpleNamespace(cookies_str=""),
    )
    with pytest.raises(m.exc.ParseException, match="需要登录"):
        asyncio.run(m.search.search(parser, "猫"))


@pytest.mark.parametrize(
    ("name", "results", "url", "duration"),
    [
        (
            "douyin",
            [
                {"type": 4},
                {
                    "aweme_info": {
                        "aweme_id": "12",
                        "desc": "标题",
                        "video": {"duration": 65000, "cover": {"url_list": ["c"]}},
                    }
                },
            ],
            "https://www.douyin.com/video/12",
            "1:05",
        ),
        (
            "kuaishou",
            [{"author": {"name": "a"}, "photo": {"id": "3x", "caption": "标题"}}],
            "https://www.kuaishou.com/short-video/3x",
            "",
        ),
        (
            "xhs",
            [
                {"model_type": "rec_query"},
                {
                    "id": "6a",
                    "xsec_token": "t=",
                    "note_card": {"display_title": "标题", "type": "video"},
                },
            ],
            "https://www.xiaohongshu.com/explore/6a?xsec_token=t%3D&xsec_source=pc_search",
            "",
        ),
        (
            "zhihu",
            [
                {"type": "relevant_query"},
                {
                    "object": {
                        "type": "answer",
                        "id": "2",
                        "question": {"id": "1", "name": "<em>标题</em>"},
                    }
                },
            ],
            "https://www.zhihu.com/question/1/answer/2",
            "",
        ),
    ],
)
def test_browser_results(m, monkeypatch, name, results, url, duration):
    monkeypatch.setattr(m.browser, "_capture", AsyncMock(return_value=results))
    [item] = asyncio.run(getattr(m.browser, name)(None, "猫", 1))
    assert (item.title, item.url, item.duration) == ("标题", url, duration)


def test_bilibili_clock(m):
    assert m.sites._bili_clock("5:5") == "5:05"
    assert m.sites._bili_clock("125:7") == "2:05:07"


def test_page_limit_and_login_wall(m, monkeypatch):
    session = make_session(m, monkeypatch, [15] + [10] * 30)
    site = m.search.search

    async def first_page_only(parser, keyword, page):
        if page > 1:
            raise m.exc.ParseException("要求登录")
        return await site(parser, keyword, page)

    async def run():
        with pytest.raises(m.exc.ParseException, match="最多翻到"):
            await session.show(m.session.MAX_PAGE + 1)
        assert not session.items  # 超限时不发请求
        monkeypatch.setattr(m.search, "search", first_page_only)
        assert len(await session.show(2)) == 5  # 取到多少展示多少
        with pytest.raises(m.exc.ParseException, match="要求登录"):
            await session.show(3)

    asyncio.run(run())
