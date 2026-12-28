"""能直接请求接口的平台"""

from __future__ import annotations

from typing import Any

from ..exception import ParseException
from ..utils import fmt_count
from .item import SearchItem, clock, plain


async def bilibili(parser, keyword: str, page: int) -> list[SearchItem]:
    results = await parser.search.videos(keyword, page)
    items = []
    for video in results:
        if not (bvid := video.get("bvid")):
            continue
        cover = str(video.get("pic") or "")
        items.append(
            SearchItem(
                title=plain(video.get("title")),
                url=f"https://www.bilibili.com/video/{bvid}",
                cover=f"https:{cover}" if cover.startswith("//") else cover or None,
                author=plain(video.get("author")),
                duration=_bili_clock(str(video.get("duration") or "")),
                stats=[
                    f"{fmt_count(video.get('play') or 0)}播放",
                    f"{fmt_count(video.get('danmaku') or 0)}弹幕",
                ],
                timestamp=video.get("pubdate"),
            )
        )
    return items


def _bili_clock(text: str) -> str:
    """B站给的时长是 分:秒 且不补零 (125:5), 统一成常见写法"""
    minutes, _, seconds = text.partition(":")
    if not (minutes.isdigit() and seconds.isdigit()):
        return text
    return clock(int(minutes) * 60 + int(seconds))


async def acfun(parser, keyword: str, page: int) -> list[SearchItem]:
    async with parser.session.get(
        "https://www.acfun.cn/rest/pc-direct/search/video",
        params={"keyword": keyword, "pCursor": page, "requestId": ""},
        headers=parser.headers,
    ) as resp:
        data = await resp.json(content_type=None)
    if data.get("result") != 0:
        raise ParseException("A站搜索失败，请稍后重试")
    return [
        SearchItem(
            title=plain(video.get("title")),
            url=f"https://www.acfun.cn/v/ac{video['contentId']}",
            cover=video.get("coverUrl"),
            author=plain(video.get("userName")),
            duration=str(video.get("playDuration") or ""),
            stats=[
                f"{fmt_count(video.get('viewCount') or 0)}播放",
                f"{fmt_count(video.get('danmuCount') or 0)}弹幕",
            ],
            timestamp=(video.get("ctime") or 0) // 1000 or None,
        )
        for video in data.get("videoList") or []
        if video.get("contentId")
    ]


async def weibo(parser, keyword: str, page: int) -> list[SearchItem]:
    payload = await parser.web.get(
        "api/container/getIndex",
        {
            "containerid": f"100103type=60&q={keyword}&t=0",
            "page_type": "searchall",
            "page": page,
        },
    )
    items = []
    for card in (payload.get("data") or {}).get("cards") or []:
        # 有的结果直接是一条微博, 有的包在分组里
        for entry in [card, *(card.get("card_group") or [])]:
            if blog := entry.get("mblog"):
                items.append(_weibo_item(blog))
    return items


def _weibo_item(blog: dict[str, Any]) -> SearchItem:
    page_info = blog.get("page_info") or {}
    cover = blog.get("bmiddle_pic") or (page_info.get("page_pic") or {}).get("url")
    stats = [
        f"{fmt_count(blog.get('attitudes_count') or 0)}赞",
        f"{fmt_count(blog.get('comments_count') or 0)}评论",
    ]
    if page_info.get("type") == "video":
        stats.insert(0, "视频")
    elif count := blog.get("pic_num"):
        stats.insert(0, f"{count}图")
    return SearchItem(
        title=plain(blog.get("text")),
        url=f"https://m.weibo.cn/detail/{blog['id']}",
        cover=cover,
        author=(blog.get("user") or {}).get("screen_name") or "",
        stats=stats,
    )


async def nga(parser, keyword: str, page: int) -> list[SearchItem]:
    if not parser.cookiejar.cookies_str:
        raise ParseException("NGA 只允许登录用户搜索，请先在配置里填写 NGA Cookie")
    data = await parser.get_json("thread.php", {"key": keyword, "page": page})
    topics = data.get("__T") or []
    topics = topics.values() if isinstance(topics, dict) else topics
    return [
        SearchItem(
            title=plain(topic.get("subject")),
            url=f"https://bbs.nga.cn/read.php?tid={topic['tid']}",
            author=str(topic.get("author") or ""),
            stats=[f"{fmt_count(topic.get('replies') or 0)}回复"],
            timestamp=topic.get("postdate"),
        )
        for topic in topics
        if topic.get("tid")
    ]


async def youtube(parser, keyword: str, page: int) -> list[SearchItem]:
    if page > 1:
        return []
    async with parser.session.post(
        "https://www.youtube.com/youtubei/v1/search",
        json={
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": "2.20250101.00.00",
                    "hl": "zh-CN",
                }
            },
            "query": keyword,
            "params": "EgIQAQ%3D%3D",  # 只看视频
        },
        headers={"User-Agent": parser.headers["User-Agent"]},
    ) as resp:
        data = await resp.json(content_type=None)
    return [_youtube_item(video) for video in _find(data, "videoRenderer")]


def _youtube_item(video: dict[str, Any]) -> SearchItem:
    def text(key: str) -> str:
        node = video.get(key) or {}
        return node.get("simpleText") or "".join(
            run.get("text", "") for run in node.get("runs") or []
        )

    return SearchItem(
        title=text("title"),
        url=f"https://www.youtube.com/watch?v={video['videoId']}",
        cover=f"https://i.ytimg.com/vi/{video['videoId']}/mqdefault.jpg",
        author=text("ownerText") or text("longBylineText"),
        duration=text("lengthText"),
        stats=[s for s in (text("shortViewCountText"), text("publishedTimeText")) if s],
    )


def _find(node: Any, key: str) -> list[dict]:
    """按出现顺序收集嵌套结构里所有叫 key 的节点"""
    if isinstance(node, list):
        return [found for child in node for found in _find(child, key)]
    if not isinstance(node, dict):
        return []
    found = []
    for name, child in node.items():
        found += [child] if name == key else _find(child, key)
    return found
