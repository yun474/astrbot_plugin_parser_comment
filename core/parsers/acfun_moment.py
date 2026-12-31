"""A站动态"""

from __future__ import annotations

from datetime import datetime

from ..exception import ParseException
from ._post import Part, add_pictures, build_post, request_json
from .comments import acfun as acfun_comments

API = "https://www.acfun.cn/rest/pc-direct/moment/detail"


async def parse_moment(parser, moment_id: str):
    payload = await request_json(parser, API, params={"momentId": moment_id})
    moment = payload.get("moment")
    if payload.get("result") != 0 or not moment:
        raise ParseException(payload.get("error_msg") or "动态不存在或已删除")

    text = str(moment.get("text") or "").strip()
    parts: list[Part] = [text] if text else []
    add_pictures(
        parts,
        [i.get("originUrl") or i.get("expandedUrl") for i in moment.get("imgs") or []],
    )
    if not parts:
        raise ParseException("动态没有可以展示的内容")
    user = moment.get("user") or {}
    try:
        created = datetime.strptime(str(moment.get("createTime")), "%Y-%m-%d")
        timestamp = int(created.replace(tzinfo=parser.cfg.timezone).timestamp())
    except ValueError:
        timestamp = None
    result = build_post(
        parser,
        title="动态",
        url=f"https://m.acfun.cn/communityCircle/moment/{moment_id}",
        parts=parts,
        author=str(user.get("name") or user.get("userName") or ""),
        avatar=user.get("headUrl"),
        timestamp=timestamp,
    )
    return parser.comment_service.attach(
        result,
        f"moment_{moment_id}",
        lambda: acfun_comments.fetch(parser, int(moment_id), acfun_comments.MOMENT),
        title=text,
        stats=[
            ("like", "点赞", moment.get("likeCount")),
            ("coin", "香蕉", moment.get("bananaCount")),
            ("share", "分享", moment.get("shareCount")),
            ("reply", "评论", moment.get("commentCount")),
        ],
    )
