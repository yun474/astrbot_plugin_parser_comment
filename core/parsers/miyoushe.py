"""米游社帖子, 以及原神千星奇域关卡页"""

from __future__ import annotations

import json
import re
from typing import ClassVar
from urllib.parse import unquote

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..data import Platform
from ..download import Downloader
from ..exception import ParseException
from ._post import (
    Part,
    Picture,
    add_pictures,
    build_post,
    pick_video,
    request_json,
    split_article,
)
from .base import BaseParser, handle
from .comments import miyoushe as miyoushe_comments

POST_API = "https://bbs-api.miyoushe.com/post/wapi/getPostFull"
LEVEL_API = (
    "https://bbs-api.miyoushe.com/community/ugc_community/web/api/level/full/info"
)
LEVEL_PAGE = "https://act.miyoushe.com/ys/ugc_community/mx/#/pages/level-detail/index"

GAMES = {
    1: "bh3",
    2: "ys",
    3: "bh2",
    4: "wd",
    5: "dby",
    6: "sr",
    8: "zzz",
    9: "hna",
    10: "planet",
}
"""接口里的游戏编号 -> 网址里的分区名"""


def post_url(game_id, post_id) -> str:
    return f"https://www.miyoushe.com/{GAMES.get(game_id, 'ys')}/article/{post_id}"


class MiyousheParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name="miyoushe", display_name="米游社")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.miyoushe
        self.headers.update({"Referer": "https://www.miyoushe.com/"})
        self.comment_service = CommentCardService(self)

    @handle("miyoushe.com/", r"miyoushe\.com/\S*?article/(?P<post_id>\d+)")
    async def _parse_post(self, searched: re.Match[str]):
        post_id = searched.group("post_id")
        payload = await request_json(self, POST_API, params={"post_id": post_id})
        full = (payload.get("data") or {}).get("post") or {}
        post = full.get("post")
        if payload.get("retcode") != 0 or not post:
            raise ParseException(payload.get("message") or "帖子不存在或已删除")

        parts = self._body(str(post.get("content") or ""))
        add_pictures(parts, post.get("images") or [])
        parts.extend(self._videos(full.get("vod_list") or []))
        if not parts:
            raise ParseException("帖子没有可以展示的内容")
        user = full.get("user") or {}
        result = build_post(
            self,
            title=str(post.get("subject") or ""),
            url=post_url(post.get("game_id"), post_id),
            parts=parts,
            author=user.get("nickname") or "",
            avatar=user.get("avatar_url"),
            timestamp=int(post.get("created_at") or 0) or None,
        )
        stat = full.get("stat") or {}
        return self.comment_service.attach(
            result,
            post_id,
            lambda: miyoushe_comments.fetch(self, post_id),
            stats=[
                ("view", "浏览", stat.get("view_num")),
                ("like", "点赞", stat.get("like_num")),
                ("favorite", "收藏", stat.get("bookmark_num")),
                ("reply", "评论", stat.get("reply_num")),
            ],
        )

    @staticmethod
    def _body(content: str) -> list[Part]:
        """正文有三种: HTML、只有 describe 的 JSON、纯文字"""
        if content.lstrip().startswith("{"):
            try:
                content = str(json.loads(content).get("describe") or "")
            except ValueError:
                pass
        if not re.search(r"<\w+[^>]*>", content):
            return [content.strip()] if content.strip() else []
        return split_article(
            content,
            # 图片上的“超链图片”角标不是正文
            embed=lambda tag: (
                "" if "ql-image-mask" in (tag.get("class") or []) else None
            ),
        )

    def _videos(self, vods: list[dict]) -> list[Part]:
        videos: list[Part] = []
        for vod in vods:
            stream = pick_video(
                vod.get("resolutions") or [], self.cfg.prefer_video_size
            )
            if stream:
                videos.append(
                    self.create_video_content(
                        stream["url"],
                        vod.get("cover"),
                        int(vod.get("duration") or 0) / 1000,
                        video_name=f"miyoushe_{vod.get('id')}_{stream.get('definition')}.mp4",
                    )
                )
        return videos

    @handle(
        "act.miyoushe.com/ys/ugc_community",
        r"act\.miyoushe\.com/ys/ugc_community/(?P<rest>\S+)",
    )
    async def _parse_level(self, searched: re.Match[str]):
        rest = unquote(searched.group("rest"))
        level_id = re.search(r"\bid=(\d+)", rest)
        region = re.search(r"\bregion=(\w+)", rest)
        if level_id is None:
            raise ParseException("链接里没有关卡编号")
        level_id, region = level_id[1], region[1] if region else "cn_gf01"
        payload = await request_json(
            self,
            LEVEL_API,
            method="POST",
            json={
                "level_id": int(level_id),
                "region": region,
                "agg_req_list": [
                    {"api_name": "level_detail"},
                    {"api_name": "developer_info"},
                ],
            },
        )
        parts_map = (payload.get("data") or {}).get("resp_map") or {}

        def section(name: str, key: str) -> dict:
            return ((parts_map.get(name) or {}).get("data") or {}).get(key) or {}

        level = section("level_detail", "level_detail_response").get("level_info")
        if not level or not level.get("level_name"):
            raise ParseException("关卡不存在或已下架")
        user = (
            section("developer_info", "developer_news_response").get("developer") or {}
        ).get("mys_user_info") or {}

        facts = [
            ("热度", level.get("hot_score")),
            ("好评率", level.get("good_rate")),
            ("类型", level.get("play_type")),
            ("标签", " / ".join(level.get("play_tags") or [])),
        ]
        parts: list[Part] = []
        if cover := (level.get("cover_img") or {}).get("url"):
            parts.append(Picture(cover))
        parts.append("\n".join(f"{name}：{value}" for name, value in facts if value))
        parts.append(str(level.get("level_intro") or level.get("desc") or ""))
        add_pictures(parts, [i.get("url") for i in level.get("images") or []])
        return build_post(
            self,
            title=level["level_name"],
            url=f"{LEVEL_PAGE}?id={level_id}&region={region}",
            parts=parts,
            author=user.get("nickname") or "",
            avatar=user.get("avatar_url"),
        )
