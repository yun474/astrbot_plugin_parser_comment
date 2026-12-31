"""老福特 (LOFTER) 图文和视频帖"""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..data import Platform
from ..download import Downloader
from ..exception import ParseException
from ._post import Part, add_pictures, build_post, request_json, split_article
from .base import BaseParser, handle
from .comments import lofter as lofter_comments

DETAIL_API = "https://api.lofter.com/oldapi/post/detail.api"
PRODUCT = "lofter-android-8.1.20"


def post_url(blog_name: str, blog_id: int, post_id: int) -> str:
    return f"https://{blog_name}.lofter.com/post/{blog_id:x}_{post_id:x}"


class LofterParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name="lofter", display_name="老福特")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.lofter
        self.headers.update({"Referer": "https://www.lofter.com/"})
        self.comment_service = CommentCardService(self)

    @handle("s.lofter.com/", r"s\.lofter\.com/[\w\-/]+")
    async def _parse_short(self, searched: re.Match[str]):
        url = await self.get_final_url(f"https://{searched.group(0)}", self.headers)
        if "s.lofter.com/" in url:
            raise ParseException("短链已失效")
        keyword, matched = self.search_url(url)
        return await self.parse(keyword, matched)

    @handle(
        "lofter.com/",
        r"lofter\.com/(?:lpost|post)/(?P<blog>[0-9a-f]+)_(?P<post>[0-9a-f]+)",
    )
    async def _parse_post(self, searched: re.Match[str]):
        blog_id, post_id = (int(searched.group(k), 16) for k in ("blog", "post"))
        payload = await request_json(
            self,
            DETAIL_API,
            method="POST",
            params={"product": PRODUCT},
            data={"targetblogid": str(blog_id), "postid": str(post_id)},
        )
        posts = (payload.get("response") or {}).get("posts") or []
        post = posts[0].get("post") if posts else None
        if (payload.get("meta") or {}).get("status") != 200 or not post:
            raise ParseException("帖子不存在、已删除或仅部分人可见")

        blog = post.get("blogInfo") or {}
        parts = self._parts(post)
        if not parts:
            raise ParseException("帖子没有可以展示的内容")
        result = build_post(
            self,
            title=str(post.get("title") or ""),
            url=post_url(blog.get("blogName") or "www", blog_id, post_id),
            parts=parts,
            author=blog.get("blogNickName") or "",
            avatar=blog.get("bigAvaImg"),
            timestamp=int(post.get("publishTime") or 0) // 1000 or None,
        )
        count = post.get("postCount") or {}
        return self.comment_service.attach(
            result,
            post_id,
            lambda: lofter_comments.fetch(self, blog_id, post_id),
            stats=[
                ("play", "播放", _loads(post.get("embed"), {}).get("playCount")),
                ("like", "喜欢", count.get("favoriteCount")),
                ("share", "推荐", count.get("shareCount")),
                ("favorite", "收藏", count.get("subscribeCount")),
                ("reply", "评论", count.get("responseCount")),
            ],
        )

    def _parts(self, post: dict) -> list[Part]:
        parts = split_article(str(post.get("content") or post.get("caption") or ""))
        add_pictures(
            parts,
            [
                photo.get("orign") or photo.get("raw")
                for photo in _loads(post.get("photoLinks"), [])
            ],
        )
        embed = _loads(post.get("embed"), {})
        if embed.get("type") == "uservideo" and embed.get("originUrl"):
            parts.append(
                self.create_video_content(
                    embed["originUrl"],
                    embed.get("video_img_url"),
                    float(embed.get("duration") or 0),
                    video_name=f"lofter_{post.get('id')}.mp4",
                )
            )
        if tags := post.get("tagList"):
            parts.append(" ".join(f"#{tag}" for tag in tags))
        return parts


def _loads(raw: Any, default: Any) -> Any:
    """photoLinks 和 embed 是套在字段里的 JSON 字符串"""
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default
