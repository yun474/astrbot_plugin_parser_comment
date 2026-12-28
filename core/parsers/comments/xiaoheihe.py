import re

from ...comment_card import MAX_REPLIES, make_comment
from . import html_message


def parse_comment(item: dict, op_id, replies: list[dict] | None = None) -> dict | None:
    user = item.get("user") or {}
    message, emotes = html_message(item.get("text") or "")
    # 表情写成 [cube_开心] 这样的代码, 去掉分组名更好读
    message = re.sub(r"\[[a-z0-9]+_([^\[\]]+)\]", r"[\1]", message)
    user_id = user.get("userid") or item.get("userid")
    return make_comment(
        item.get("commentid"),
        user.get("username") or "小黑盒用户",
        message,
        avatar=user.get("avatar") or "",
        pictures=[img.get("url") for img in item.get("imgs") or []],
        likes=item.get("up"),
        time=item.get("create_at"),
        location=item.get("ip_location") or "",
        author=op_id and str(user_id) == str(op_id),
        reply_count=item.get("child_num"),
        replies=replies,
        emotes=emotes,
    )


def parse_comments(link: dict, groups: list) -> tuple[list[dict], int]:
    """帖子接口自带首页评论: 每组第一条是主楼, 后面是回复"""
    op_id = (link.get("user") or {}).get("userid") or link.get("userid")
    comments = []
    for group in groups or []:
        rows = group.get("comment") or []
        if not rows:
            continue
        replies = [
            c for r in rows[1 : MAX_REPLIES + 1] if (c := parse_comment(r, op_id))
        ]
        comments.append(parse_comment(rows[0], op_id, replies))
    comments = [c for c in comments if c]
    return comments, int(link.get("comment_num") or len(comments))
