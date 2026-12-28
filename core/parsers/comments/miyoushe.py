import json
import re

from ...comment_card import MAX_REPLIES, make_comment
from .._post import request_json

API = "https://bbs-api.miyoushe.com/post/wapi/getPostReplies"


def _content(reply: dict) -> tuple[str, list[str]]:
    """struct_content 是富文本片段列表, 图片只出现在这里"""
    try:
        nodes = json.loads(reply.get("struct_content") or "[]")
    except ValueError:
        nodes = []
    texts, pictures = [], []
    for node in nodes:
        insert = node.get("insert") if isinstance(node, dict) else None
        if isinstance(insert, str):
            texts.append(insert)
        elif isinstance(insert, dict) and insert.get("image"):
            pictures.append(insert["image"])
    message = "".join(texts).strip() or str(reply.get("content") or "")
    # 表情代码 _(偶像姬_糖葫芦) 换成易读的写法
    return re.sub(r"_\(([^()\n]{1,20})\)", r"[\1]", message), pictures


def parse_comment(item: dict, owner: str, pinned: str) -> dict | None:
    reply, user, stat = (item.get(k) or {} for k in ("reply", "user", "stat"))
    message, pictures = _content(reply)
    rows = (item.get("sub_replies") or [])[:MAX_REPLIES]
    return make_comment(
        reply.get("reply_id"),
        user.get("nickname") or "米游社用户",
        message,
        avatar=user.get("avatar_url") or "",
        pictures=pictures,
        likes=stat.get("like_num"),
        time=reply.get("created_at"),
        location=user.get("ip_region") or "",
        author=str(user.get("uid")) == owner,
        pinned=str(reply.get("reply_id")) == pinned,
        reply_count=stat.get("sub_num"),
        replies=[c for r in rows if (c := parse_comment(r, owner, pinned))],
    )


async def fetch(parser, post_id: str) -> tuple[list[dict], int]:
    payload = await request_json(
        parser, API, params={"post_id": post_id, "is_hot": "true", "size": "20"}
    )
    data = payload.get("data") or {}
    owner, pinned = str(data.get("post_owner_uid")), str(data.get("pin_reply_id"))
    comments = [parse_comment(i, owner, pinned) for i in data.get("list") or []]
    return [c for c in comments if c], int(data.get("total_reply_num") or 0)
