"""TapTap 社区动态和视频"""

from __future__ import annotations

import re
from typing import ClassVar

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..data import Platform, VideoContent
from ..download import Downloader
from ..exception import ParseException
from ._post import Part, add_pictures, build_post, request_json
from .base import BaseParser, handle
from .comments import taptap as taptap_comments
from .comments.taptap import X_UA, image_url, read_nodes

API = "https://www.taptap.cn/webapiv2"


class TapTapParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name="taptap", display_name="TapTap")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.taptap
        self.headers.update({"Referer": "https://www.taptap.cn/"})
        self.comment_service = CommentCardService(self)

    @handle("taptap.cn/", r"taptap\.cn/(?:moment|explore)/(?P<id>\d+)")
    @handle("taptap.com/", r"taptap\.com/(?:moment|explore)/(?P<id>\d+)")
    async def _parse(self, searched: re.Match[str]):
        moment_id = searched.group("id")
        payload = await request_json(
            self, f"{API}/moment/v3/detail", params={"id": moment_id, "X-UA": X_UA}
        )
        data = payload.get("data") or {}
        moment = data.get("moment")
        if not moment:
            raise ParseException(data.get("msg") or "帖子不存在或已删除")

        topic, sharing = moment.get("topic") or {}, moment.get("sharing") or {}
        post = data.get("first_post") or {}
        parts, _ = read_nodes((post.get("contents") or {}).get("json"))
        add_pictures(
            parts,
            [
                image_url(image)
                for key in ("images", "footer_images")
                for image in post.get(key) or []
            ],
        )
        if video_id := (topic.get("pin_video") or {}).get("video_id"):
            parts.append(await self._video(str(video_id)))
        if not parts:
            raise ParseException("帖子没有可以展示的内容")

        author = moment.get("author") or {}
        user = author.get("user") or {}
        result = build_post(
            self,
            title=str(topic.get("title") or sharing.get("title") or ""),
            url=f"https://www.taptap.cn/moment/{moment_id}",
            parts=parts,
            author=user.get("name") or (author.get("app") or {}).get("title") or "",
            avatar=user.get("avatar"),
            timestamp=moment.get("publish_time") or moment.get("created_time"),
        )
        stat = moment.get("stat") or {}
        return self.comment_service.attach(
            result,
            moment_id,
            lambda: taptap_comments.fetch(self, moment_id, user.get("id")),
            stats=[
                ("view", "浏览", stat.get("pv_total")),
                ("play", "播放", stat.get("play_total")),
                ("like", "点赞", stat.get("ups")),
                ("reply", "评论", stat.get("comments")),
            ],
        )

    async def _video(self, video_id: str) -> Part:
        payload = await request_json(
            self,
            f"{API}/video-resource/v1/multi-get",
            params={"video_ids": video_id, "X-UA": X_UA},
        )
        videos = (payload.get("data") or {}).get("list") or [{}]
        video = videos[0]
        # 播放地址带时效签名, 取到后马上下载
        url = (video.get("play_url") or {}).get("url")
        if not url:
            return "［视频请打开原文观看］"
        duration = (video.get("info") or {}).get("duration") or 0
        content: VideoContent = self.create_video_content_by_task(
            self.downloader.ytdlp_download_video_relaxed(
                url,
                headers=self.headers,
                proxy=self.proxy,
                format="bv*+ba/b",
                format_sort=["res:720", "vcodec:h264"],
                file_stem=f"taptap_{video_id}",
                duration=duration,
            ),
            image_url(video.get("raw_cover") or video.get("thumbnail")) or None,
            duration,
        )
        return content
