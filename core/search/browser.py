"""接口带网页签名的平台: 用共享浏览器打开搜索页, 读页面自己发出的搜索请求

这些平台不对游客开放搜索, 没有登录 Cookie 时直接提示, 不去碰验证码。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode

from ..cookie import CookieJar
from ..exception import ParseException
from ..utils import fmt_count
from .item import SearchItem, clock, plain

TIMEOUT = 25


async def _capture(
    parser, url: str, api: tuple[str, ...], pick: Callable[[dict], Any]
) -> list[dict]:
    """打开搜索页, 返回首个取得到结果列表的接口响应

    Args:
        api: 搜索接口路径, 命中任意一个即可
        pick: 从响应里取结果列表, 没有结果列表时返回 None
    """
    label = parser.platform.display_name
    jar = getattr(parser, "cookiejar", None) or CookieJar(
        parser.cfg, parser.mycfg, domain=f"{parser.platform.name}.com"
    )
    if not jar.cookies_str:
        raise ParseException(f"{label}搜索需要登录，请先扫码登录或填写 Cookie")
    options: dict[str, Any] = {
        "locale": "zh-CN",
        "viewport": {"width": 1280, "height": 900},
    }
    if parser.proxy:
        options["proxy"] = {"server": parser.proxy}
    found: asyncio.Future[list[dict]] = asyncio.get_running_loop().create_future()

    async def on_response(response) -> None:
        if not any(path in response.url for path in api):
            return
        try:
            results = pick(await response.json())
        except Exception:
            return  # 不是 JSON, 或页面已经关了
        if results is not None and not found.done():
            found.set_result(results)

    await parser.html_renderer.wait_ready()
    async with parser.html_renderer.browser_context(**options) as context:
        await context.add_cookies(jar.browser_cookies())
        page = await context.new_page()
        page.on("response", on_response)
        try:
            async with asyncio.timeout(TIMEOUT):
                await page.goto(url, wait_until="domcontentloaded")
                return await found
        except TimeoutError as e:
            raise ParseException(
                f"{label}没有返回搜索结果，登录可能已失效或触发了人机验证，请重新登录"
            ) from e


async def douyin(parser, keyword: str, page: int) -> list[SearchItem]:
    if page > 1:
        return []
    results = await _capture(
        parser,
        f"https://www.douyin.com/search/{quote(keyword, safe='')}?type=video",
        ("/aweme/v1/web/search/item/", "/aweme/v1/web/general/search/single/"),
        lambda d: d.get("data") if d.get("status_code") == 0 else None,
    )
    items = []
    for result in results:
        aweme = result.get("aweme_info") or {}
        if not (aweme_id := aweme.get("aweme_id")):
            continue
        video = aweme.get("video") or {}
        covers = (video.get("cover") or {}).get("url_list") or []
        items.append(
            SearchItem(
                title=plain(aweme.get("desc")) or "无标题",
                url=f"https://www.douyin.com/video/{aweme_id}",
                cover=next(iter(covers), None),
                author=(aweme.get("author") or {}).get("nickname") or "",
                duration=clock((video.get("duration") or 0) / 1000),
                stats=[
                    f"{fmt_count((aweme.get('statistics') or {}).get('digg_count') or 0)}赞"
                ],
                timestamp=aweme.get("create_time"),
            )
        )
    return items


def _kuaishou_feeds(data: dict) -> list[dict] | None:
    data = data.get("data") or data
    return (data.get("visionSearchPhoto") or data).get("feeds")


async def kuaishou(parser, keyword: str, page: int) -> list[SearchItem]:
    if page > 1:
        return []
    results = await _capture(
        parser,
        "https://www.kuaishou.com/search/video?" + urlencode({"searchKey": keyword}),
        ("/graphql", "/rest/v/search/feed"),
        _kuaishou_feeds,
    )
    return [
        SearchItem(
            title=plain(photo.get("caption")) or "无标题",
            url=f"https://www.kuaishou.com/short-video/{photo['id']}",
            cover=photo.get("coverUrl"),
            author=(feed.get("author") or {}).get("name") or "",
            duration=clock((photo.get("duration") or 0) / 1000),
            stats=[f"{photo.get('likeCount') or 0}赞"],
            timestamp=(photo.get("timestamp") or 0) // 1000 or None,
        )
        for feed in results
        if (photo := feed.get("photo") or {}).get("id")
    ]


async def xhs(parser, keyword: str, page: int) -> list[SearchItem]:
    if page > 1:
        return []
    query = {"keyword": keyword, "source": "web_explore_feed"}
    results = await _capture(
        parser,
        "https://www.xiaohongshu.com/search_result?" + urlencode(query),
        ("/api/sns/web/v1/search/notes",),
        lambda d: (d.get("data") or {}).get("items") if d.get("success") else None,
    )
    items = []
    for result in results:
        note = result.get("note_card")
        if not note:
            continue
        # 没有 xsec_token 的笔记链接打不开
        token = urlencode(
            {"xsec_token": result.get("xsec_token") or "", "xsec_source": "pc_search"}
        )
        likes = (note.get("interact_info") or {}).get("liked_count") or 0
        user = note.get("user") or {}
        items.append(
            SearchItem(
                title=plain(note.get("display_title")) or "无标题",
                url=f"https://www.xiaohongshu.com/explore/{result['id']}?{token}",
                cover=(note.get("cover") or {}).get("url_default"),
                author=user.get("nickname") or user.get("nick_name") or "",
                stats=["视频" if note.get("type") == "video" else "图文", f"{likes}赞"],
            )
        )
    return items


async def zhihu(parser, keyword: str, page: int) -> list[SearchItem]:
    if page > 1:
        return []
    results = await _capture(
        parser,
        "https://www.zhihu.com/search?" + urlencode({"type": "content", "q": keyword}),
        ("/api/v4/search_v3",),
        lambda d: d.get("data"),
    )
    items = []
    for result in results:
        obj = result.get("object") or {}
        question = obj.get("question") or {}
        if obj.get("type") == "answer" and question.get("id"):
            url = f"https://www.zhihu.com/question/{question['id']}/answer/{obj['id']}"
        elif obj.get("type") == "article":
            url = f"https://zhuanlan.zhihu.com/p/{obj['id']}"
        else:
            continue
        items.append(
            SearchItem(
                title=plain(question.get("name") or obj.get("title")),
                url=url,
                cover=obj.get("thumbnail_url") or None,
                author=plain((obj.get("author") or {}).get("name")),
                stats=[
                    "回答" if obj["type"] == "answer" else "文章",
                    f"{fmt_count(obj.get('voteup_count') or 0)}赞同",
                ],
                timestamp=obj.get("created_time"),
            )
        )
    return items
