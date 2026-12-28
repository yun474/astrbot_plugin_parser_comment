import re

from ...comment_card import MAX_REPLIES, make_comment
from . import by_heat, html_message

API = "https://www.acfun.cn/rest/pc-direct/comment/list"
VIDEO = 3
MOMENT = 4


def parse_comment(item: dict, replies: list[dict] | None = None) -> dict | None:
    raw = str(item.get("content") or "")
    pictures = re.findall(r"\[img[^\]]*\](https?://[^\[]+)\[/img\]", raw)
    raw = re.sub(r"\[img[^\]]*\].*?\[/img\]", "", raw)
    raw = re.sub(r"\[emot=[^\]]*\]", "[表情]", raw)
    raw = re.sub(r"\[/?(?:at|b|i|u|s|size|color|font|back)\b[^\]]*\]", "", raw)
    message, _ = html_message(raw)
    heads = item.get("headUrl") or [{}]
    return make_comment(
        item.get("commentId"),
        item.get("userName") or "A站用户",
        message,
        avatar=heads[0].get("url") or "",
        pictures=pictures,
        likes=item.get("likeCount"),
        time=int(item.get("timestamp") or 0) // 1000,
        author=item.get("isUp"),
        pinned=item.get("isSticky"),
        reply_count=item.get("subCommentCount"),
        replies=replies,
    )


async def fetch(parser, acid: int, source_type: int = VIDEO) -> tuple[list[dict], int]:
    async with parser.session.get(
        API,
        params={"sourceId": acid, "sourceType": source_type, "page": 1},
        headers=parser.headers,
    ) as resp:
        resp.raise_for_status()
        data = await resp.json(content_type=None)
    subs = data.get("subCommentsMap") or {}
    comments, seen = [], set()
    for key in ("stickyComments", "hotComments", "rootComments"):
        for item in data.get(key) or []:
            if item.get("commentId") in seen:
                continue
            seen.add(item.get("commentId"))
            rows = (subs.get(str(item.get("commentId"))) or {}).get("subComments") or []
            replies = [c for r in rows[:MAX_REPLIES] if (c := parse_comment(r))]
            comments.append(parse_comment(item, replies))
    return by_heat(comments), int(data.get("commentCount") or 0)
