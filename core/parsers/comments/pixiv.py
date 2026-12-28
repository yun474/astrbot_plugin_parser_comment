from datetime import datetime, timedelta, timezone

from ...comment_card import make_comment

STAMP = "https://s.pximg.net/common/images/stamp/generated-stamps/{}_s.jpg"
JST = timezone(timedelta(hours=9))


def _timestamp(value) -> int:
    try:
        moment = datetime.strptime(str(value), "%Y-%m-%d %H:%M")
    except ValueError:
        return 0
    return int(moment.replace(tzinfo=JST).timestamp())


def parse_comment(item: dict) -> dict | None:
    stamp = item.get("stampId")
    return make_comment(
        item.get("id"),
        item.get("userName") or "Pixiv 用户",
        item.get("comment") or "",
        avatar=item.get("img") or "",
        pictures=[STAMP.format(stamp)] if stamp else [],
        time=_timestamp(item.get("commentDate")),
    )


async def fetch(parser, kind: str, cid: str, total: int) -> tuple[list[dict], int]:
    body = await parser.ajax(
        f"{kind}s/comments/roots", **{f"{kind}_id": cid, "offset": "0", "limit": "20"}
    )
    comments = [parse_comment(item) for item in body.get("comments") or []]
    return [c for c in comments if c], total
