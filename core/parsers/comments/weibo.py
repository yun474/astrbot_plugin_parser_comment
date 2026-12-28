from datetime import datetime

from ...comment_card import MAX_REPLIES, make_comment
from . import html_message


def _timestamp(value: str) -> int:
    try:
        return int(datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y").timestamp())
    except (TypeError, ValueError):
        return 0


def parse_comment(item: dict, *, nested: bool = False) -> dict | None:
    user = item.get("user") or {}
    message, emotes = html_message(item.get("text") or "")
    pic = item.get("pic") or {}
    picture = (pic.get("large") or {}).get("url") or pic.get("url")
    # 接口里没有回复时 comments 是 False
    rows = [] if nested else (item.get("comments") or [])
    return make_comment(
        item.get("id"),
        user.get("screen_name") or "微博用户",
        message,
        avatar=user.get("avatar_hd") or user.get("profile_image_url") or "",
        pictures=[picture],
        likes=item.get("like_count"),
        time=_timestamp(item.get("created_at")),
        location=str(item.get("source") or "").removeprefix("来自"),
        author=item.get("is_mblog_author"),
        liked=item.get("isLikedByMblogAuthor"),
        reply_count=item.get("total_number"),
        replies=[c for r in rows[:MAX_REPLIES] if (c := parse_comment(r, nested=True))],
        emotes=emotes,
    )


async def fetch(parser, mid: str) -> tuple[list[dict], int]:
    payload = await parser.web.get(
        "comments/hotflow",
        {"id": mid, "mid": mid, "max_id_type": "0"},
        f"https://m.weibo.cn/detail/{mid}",
    )
    # 没有评论时 ok 为 0 且没有 data
    data = payload.get("data") or {}
    comments = [parse_comment(item) for item in data.get("data") or []]
    return [c for c in comments if c], int(data.get("total_number") or 0)
