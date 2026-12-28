import re

from ...comment_card import MAX_REPLIES, make_comment
from . import html_message


def parse_comment(item: dict, *, nested: bool = False) -> dict | None:
    author = item.get("author") or {}
    raw = str(item.get("content") or "")
    # 评论配图是带 comment_img 类名的链接, 文字只有「查看图片」
    pictures = re.findall(r'<a[^>]*href="([^"]+)"[^>]*comment_img', raw) or re.findall(
        r'<a[^>]*comment_img[^>]*href="([^"]+)"', raw
    )
    raw = re.sub(r"<a[^>]*comment_img[^>]*>.*?</a>", "", raw, flags=re.DOTALL)
    message, emotes = html_message(raw)
    location = next(
        (
            t.get("text")
            for t in item.get("comment_tag") or []
            if t.get("type") == "ip_info"
        ),
        "",
    )
    tags = [t.get("text") for t in item.get("author_tag") or []]
    rows = [] if nested else (item.get("child_comments") or [])
    return make_comment(
        item.get("id"),
        author.get("name") or "知乎用户",
        message,
        avatar=author.get("avatar_url") or "",
        pictures=pictures,
        likes=item.get("like_count"),
        time=item.get("created_time"),
        location=location,
        author=item.get("is_author") or "作者" in tags,
        pinned=item.get("top"),
        reply_count=item.get("child_comment_count"),
        replies=[c for r in rows[:MAX_REPLIES] if (c := parse_comment(r, nested=True))],
        emotes=emotes,
    )


async def fetch(parser, kind: str, cid: str) -> tuple[list[dict], int]:
    """kind: articles / answers / pins"""
    payload, _ = await parser._fetch_json_data(
        f"https://www.zhihu.com/api/v4/comment_v5/{kind}/{cid}/root_comment"
        "?order_by=score&limit=20",
        validator=lambda data: isinstance(data.get("data"), list),
    )
    comments = [parse_comment(item) for item in payload["data"]]
    total = (payload.get("counts") or {}).get("total_counts") or len(comments)
    return [c for c in comments if c], int(total)
