"""油管热门评论: 网页版 youtubei 接口, 不需要登录

接口把评论拆成两部分: 线程里只有编号和置顶标记, 正文、作者、点赞数在
commentEntityPayload 里, 靠评论编号对应。
"""

import re
from collections.abc import Iterator

from ...comment_card import make_comment

API = "https://www.youtube.com/youtubei/v1/next?prettyPrint=false"
CLIENT = {
    "clientName": "WEB",
    "clientVersion": "2.20251002.00.00",
    "hl": "zh-CN",
    "gl": "US",
}
SECTION = "comment-item-section"
_UNITS = {"": 1, "万": 10**4, "亿": 10**8}


def find(node, key: str) -> Iterator:
    """按出现顺序找出所有名为 key 的字段, 油管的嵌套层级经常变"""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from find(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from find(value, key)


def _count(text) -> int:
    """「1,248」「7.9万」这样的数字文字转成整数"""
    matched = re.match(r"([\d.,]+)\s*([万亿]?)", str(text or ""))
    if not matched:
        return 0
    return round(float(matched[1].replace(",", "")) * _UNITS[matched[2]])


def section_token(data: dict) -> str | None:
    """评论区的翻页凭证, 评论关闭的视频没有"""
    for section in find(data, "itemSectionRenderer"):
        if section.get("sectionIdentifier") == SECTION:
            return next(find(section, "token"), None)
    return None


def parse_comments(data: dict) -> tuple[list[dict], int]:
    pinned = {
        view.get("commentId")
        for view in find(data, "commentViewModel")
        if view.get("pinnedText")
    }
    hearted = {
        state.get("key")
        for state in find(data, "engagementToolbarStateEntityPayload")
        if state.get("heartState") == "TOOLBAR_HEART_STATE_HEARTED"
    }
    comments = []
    for entity in find(data, "commentEntityPayload"):
        prop = entity.get("properties") or {}
        author, toolbar = entity.get("author") or {}, entity.get("toolbar") or {}
        cid = prop.get("commentId")
        comments.append(
            make_comment(
                cid,
                author.get("displayName"),
                (prop.get("content") or {}).get("content"),
                avatar=author.get("avatarThumbnailUrl") or "",
                likes=_count(toolbar.get("likeCountNotliked")),
                time_text=prop.get("publishedTime") or "",
                author=author.get("isCreator"),
                liked=prop.get("toolbarStateKey") in hearted,
                pinned=cid in pinned,
                reply_count=_count(toolbar.get("replyCount")),
            )
        )
    comments = [c for c in comments if c]
    header = next(find(data, "commentsHeaderRenderer"), None) or {}
    runs = (header.get("countText") or {}).get("runs") or [{}]
    return comments, _count(runs[0].get("text")) or len(comments)


async def fetch(parser, video_id: str) -> tuple[list[dict], int]:
    async def request(**body) -> dict:
        async with parser.session.post(
            API, json={"context": {"client": CLIENT}, **body}, headers=parser.headers
        ) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None)

    token = section_token(await request(videoId=video_id))
    if not token:
        return [], 0
    return parse_comments(await request(continuation=token))
