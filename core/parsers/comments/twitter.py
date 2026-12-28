from ...comment_card import make_comment

API = "https://api.fxtwitter.com/2/conversation/{}"


def parse_comment(item: dict, op_name: str) -> dict | None:
    author = item.get("author") or {}
    # 回复开头会带上被回复的 @ 用户, 网页上不显示, 按接口给的范围去掉
    start = ((item.get("raw_text") or {}).get("display_text_range") or [0])[0]
    media = item.get("media") or {}
    pictures = [
        m.get("url") if m.get("type") == "photo" else m.get("thumbnail_url")
        for m in media.get("all") or media.get("photos") or []
    ]
    return make_comment(
        item.get("id"),
        author.get("name") or author.get("screen_name"),
        str(item.get("text") or "")[start:],
        avatar=author.get("avatar_url") or "",
        pictures=pictures,
        likes=item.get("likes"),
        time=item.get("created_timestamp"),
        author=author.get("screen_name") == op_name,
        reply_count=item.get("replies"),
    )


async def fetch(parser, tweet_id: str) -> tuple[list[dict], int]:
    async with parser.session.get(API.format(tweet_id), headers=parser.headers) as resp:
        resp.raise_for_status()
        data = await resp.json(content_type=None)
    op_name = (data.get("author") or {}).get("screen_name") or ""
    comments = [
        parse_comment(item, op_name)
        for item in data.get("replies") or []
        if item.get("type") == "status"
        and (item.get("replying_to") or {}).get("status") == tweet_id
    ]
    total = (data.get("status") or {}).get("replies") or len(comments)
    return [c for c in comments if c], int(total)
