from ...comment_card import MAX_REPLIES, make_comment
from .._post import request_json

API = "https://www.lofter.com/comment/l1/hotnew.json"


def parse_comment(item: dict, blog_id: int) -> dict | None:
    user = item.get("publisherBlogInfo") or {}
    replies = [
        c
        for r in (item.get("l2Comments") or [])[:MAX_REPLIES]
        if (c := parse_comment(r, blog_id))
    ]
    return make_comment(
        item.get("id"),
        user.get("blogNickName") or "老福特用户",
        item.get("content") or "",
        avatar=user.get("bigAvaImg") or "",
        likes=item.get("likeCount"),
        time=int(item.get("publishTime") or 0) // 1000,
        location=item.get("ipLocation") or "",
        author=user.get("blogId") == blog_id,
        pinned=item.get("top"),
        reply_count=item.get("l2Count"),
        replies=replies,
        emotes={e.get("name"): e.get("url") for e in item.get("emotes") or []},
    )


async def fetch(parser, blog_id: int, post_id: int) -> tuple[list[dict], int]:
    payload = await request_json(
        parser, API, params={"postId": str(post_id), "blogId": str(blog_id)}
    )
    data = payload.get("data") or {}
    rows, seen = [], set()
    # 热评在前, 不够时用最新评论补上
    for item in [*(data.get("hotList") or []), *(data.get("list") or [])]:
        if item.get("id") not in seen:
            seen.add(item.get("id"))
            rows.append(parse_comment(item, blog_id))
    comments = [c for c in rows if c]
    return comments, max(int(data.get("hotTotal") or 0), len(comments))
