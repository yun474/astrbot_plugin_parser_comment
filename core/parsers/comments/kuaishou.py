from uuid import uuid4

from ...comment_card import MAX_REPLIES, make_comment

API = "https://kph8gvfz.m.chenzhongtech.com/rest/wd/photo/comment/list"


def parse_comment(item: dict, replies: list[dict] | None = None) -> dict | None:
    return make_comment(
        item.get("comment_id"),
        item.get("author_name") or "快手用户",
        item.get("content"),
        avatar=item.get("headurl") or "",
        likes=item.get("likedCount"),
        time=int(item.get("timestamp") or 0) // 1000,
        location=item.get("authorArea") or "",
        reply_count=item.get("subCommentCount"),
        replies=replies,
    )


async def fetch(parser, photo_id: str) -> tuple[list[dict], int]:
    headers = {k: v for k, v in parser.ios_headers.items() if k.lower() != "cookie"}
    async with parser.session.post(
        API,
        json={"photoId": photo_id, "count": 20},
        headers={**headers, "Cookie": f"did=web_{uuid4().hex}"},
    ) as resp:
        resp.raise_for_status()
        data = await resp.json(content_type=None)
    subs = data.get("subCommentsMap") or {}
    comments = []
    for item in data.get("rootComments") or []:
        rows = (subs.get(str(item.get("comment_id"))) or {}).get("subComments") or []
        replies = [c for r in rows[:MAX_REPLIES] if (c := parse_comment(r))]
        comments.append(parse_comment(item, replies))
    return [c for c in comments if c], int(data.get("commentCount") or 0)
