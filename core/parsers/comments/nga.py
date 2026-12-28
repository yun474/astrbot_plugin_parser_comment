import re

from ...comment_card import MAX_REPLIES, make_comment
from . import by_heat, html_message


def _rows(value) -> list[dict]:
    """接口里的数组有时是列表, 有时是下标当键的字典"""
    rows = value.values() if isinstance(value, dict) else value or []
    return [row for row in rows if isinstance(row, dict)]


def _avatar(value) -> str:
    """头像字段可能是链接, 也可能是包着多张头像的 JSON 文本"""
    matched = re.search(r'https?://[^"|\s]+', str(value or "").replace("\\/", "/"))
    return matched[0].replace("img.nga.178.com", "img.nga.cn") if matched else ""


def parse_comment(parser, item: dict, users: dict, op_id) -> dict | None:
    raw = str(item.get("content") or "")
    pictures = [
        parser._image_url(url.strip())
        for url in re.findall(r"\[img\](.*?)\[/img\]", raw)
    ]
    # 回复别人时带着的引用整段去掉
    raw = re.sub(r"\[quote\].*?\[/quote\]", "", raw, flags=re.DOTALL)
    raw = re.sub(r"\[b\]Reply to .*?\[/b\]", "", raw, flags=re.DOTALL)
    raw = re.sub(r"\[s:\w+:([^\]]+)\]", r"【\1】", raw)
    message, _ = html_message(raw)
    message = parser.clean_nga_text(message).replace("【", "[").replace("】", "]")
    user = users.get(str(item.get("authorid"))) or {}
    replies = [
        c
        for r in _rows(item.get("comment"))[:MAX_REPLIES]
        if (c := parse_comment(parser, r, users, op_id))
    ]
    return make_comment(
        item.get("pid"),
        user.get("username") or "NGA 用户",
        message,
        avatar=_avatar(user.get("avatar")),
        pictures=pictures,
        likes=max(0, int(item.get("score") or 0)),
        time=item.get("postdatetimestamp"),
        location=f"{item['lou']}楼" if item.get("lou") else "",
        author=op_id and item.get("authorid") == op_id,
        reply_count=len(_rows(item.get("comment"))),
        replies=replies,
    )


async def fetch(parser, tid: str) -> tuple[list[dict], int]:
    data = await parser.get_json("read.php", {"tid": tid, "page": 1})
    topic = data.get("__T") or {}
    users = data.get("__U") or {}
    comments = [
        parse_comment(parser, row, users, topic.get("authorid"))
        for row in _rows(data.get("__R"))
        if row.get("lou")
    ]
    return by_heat(comments), int(topic.get("replies") or 0)
