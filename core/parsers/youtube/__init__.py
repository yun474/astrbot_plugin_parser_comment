import re
from typing import ClassVar

import msgspec
from aiohttp import ClientError
from astrbot.api import logger
from msgspec import Struct

from ...comment_card import CommentCardService
from ...config import PluginConfig
from ...cookie import CookieJar
from ...data import ImageContent, MediaContent, SendGroup, VideoContent
from ...download import Downloader, VideoInfo
from ..base import BaseParser, Platform, handle
from ..comments import youtube as youtube_comments
from ..native_translate import youtube_comment, youtube_video
from .card import YouTubeCardRenderer


class YouTubeParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="youtube", display_name="油管")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.youtube
        if not self.mycfg.cookies:
            logger.warning("油管Cookie未配置，将无法解析相关媒体")
        self.headers.update({"Referer": "https://www.youtube.com/"})
        self.cookiejar = CookieJar(config, self.mycfg, domain="youtube.com")
        self.comment_service = CommentCardService(
            self, lambda comment, target: youtube_comment(self, comment, target)
        )
        self.card = (
            YouTubeCardRenderer(self)
            if self.mycfg.poster_render_enable is not False
            else None
        )

    @handle("youtu", r"youtu\.be/[A-Za-z\d\._\?%&\+\-=/#]+")
    @handle(
        "youtube",
        r"youtube\.com/(?:watch|shorts)(?:/[A-Za-z\d_\-]+|\?v=[A-Za-z\d_\-]+)",
    )
    async def _parse_video(self, searched: re.Match[str]):
        return await self.parse_video(searched)

    async def parse_video(self, searched: re.Match[str]):
        # 从匹配对象中获取原始URL
        url = searched.group(0)
        video_info, author = await self._fetch_info(url)

        contents: list[MediaContent] = []
        if video_info.duration <= self.cfg.max_duration:
            # 优先 H.264 + AAC, 默认挑出来的 AV1 / Opus 在不少 QQ 客户端上播不了
            video = self.downloader.ytdlp_download_video(
                url,
                cookiefile=self.cookiejar.cookie_file,
                proxy=self.proxy,
                format="bv*[height<=720][vcodec^=avc]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]",
                node=True,
            )
            contents.append(
                self.create_video_content(
                    video,
                    video_info.thumbnail,
                    video_info.duration,
                )
            )
        return self._build_result(video_info, author, contents)

    # 关键词按长度倒序匹配, 写短了会被 youtube / youtu 抢走, 永远走不到音频解析
    @handle(
        "ymhttps://",
        r"^ym(?P<url>https://(?:www\.)?(youtu\.be/[A-Za-z\d_-]+|youtube\.com/(?:watch|shorts)(?:\?v=[A-Za-z\d_-]+|/[A-Za-z\d_-]+)))",
    )
    async def ym(self, searched: re.Match[str]):
        """获取油管的音频(需加ym前缀)"""
        url = searched.group("url")
        video_info, author = await self._fetch_info(url)

        contents: list[MediaContent] = []
        if video_info.duration <= self.cfg.max_duration:
            audio_task = self.downloader.ytdlp_download_audio(
                url,
                cookiefile=self.cookiejar.cookie_file,
                proxy=self.proxy,
                node=True,
            )
            contents.append(
                self.create_audio_content(audio_task, duration=video_info.duration)
            )
        return self._build_result(video_info, author, contents)

    async def _fetch_info(self, url: str):
        # 不传请求头, 插件通用 UA 太老, 油管会返回残缺数据 (缺发布时间等)
        video_info = await self.downloader.ytdlp_extract_info(
            url, cookiefile=self.cookiejar.cookie_file, proxy=self.proxy, node=True
        )
        return video_info, await self._fetch_author_info(video_info.channel_id)

    def _build_result(
        self, video_info: VideoInfo, author, contents: list[MediaContent]
    ):
        video = next((c for c in contents if isinstance(c, VideoContent)), None)
        cover = (
            video.cover
            if video
            else self.downloader.download_img(
                video_info.thumbnail, headers=self.headers, proxy=self.proxy
            )
        )

        def fetch_comments():
            return youtube_comments.fetch(self, video_info.id)

        send_groups = []
        if self.card is not None:
            # 评论直接拼在视频卡片下面, 一次解析只发卡片和视频
            card = self.card.build(
                video_info,
                author.avatar,
                cover,
                fetch_comments=fetch_comments
                if self.comment_service.available
                else None,
            )
            send_groups = [
                SendGroup(contents=[card], force_merge=False, render_card=False)
            ]
            if contents:
                send_groups.append(SendGroup(contents=contents, render_card=False))
        elif video is None:
            # 没有卡片也没有视频 (超时长 / 音频), 封面单独发一张
            contents = [ImageContent(cover), *contents]

        result = self.result(
            url=video_info.webpage_url,
            title=video_info.title,
            author=author,
            contents=contents,
            send_groups=send_groups,
            timestamp=video_info.timestamp,
        )
        if self.card is not None:
            return result
        result.native_translate = youtube_video(self, video_info.id)
        return self.comment_service.attach(
            result,
            video_info.id,
            fetch_comments,
            stats=[
                ("play", "观看", video_info.view_count),
                ("like", "点赞", video_info.like_count),
                ("reply", "评论", video_info.comment_count),
            ],
        )

    async def _fetch_author_info(self, channel_id: str):
        url = "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false"
        payload = {
            "context": {
                "client": {
                    "hl": "zh-HK",
                    "gl": "US",
                    "deviceMake": "Apple",
                    "deviceModel": "",
                    "clientName": "WEB",
                    "clientVersion": "2.20251002.00.00",
                    "osName": "Macintosh",
                    "osVersion": "10_15_7",
                },
                "user": {"lockedSafetyMode": False},
                "request": {
                    "useSsl": True,
                    "internalExperimentFlags": [],
                    "consistencyTokenJars": [],
                },
            },
            "browseId": channel_id,
        }
        async with self.session.post(
            url,
            json=payload,
            headers=self.headers,
            proxy=self.proxy,
        ) as resp:
            if resp.status >= 400:
                raise ClientError(f"YouTube browse API {resp.status} {resp.reason}")
            browse = msgspec.json.decode(await resp.read(), type=BrowseResponse)

        return self.create_author(browse.name, browse.avatar_url, browse.description)


class Thumbnail(Struct):
    url: str


class AvatarInfo(Struct):
    thumbnails: list[Thumbnail]


class ChannelMetadataRenderer(Struct):
    title: str
    description: str
    avatar: AvatarInfo


class Metadata(Struct):
    channelMetadataRenderer: ChannelMetadataRenderer


class Avatar(Struct):
    thumbnails: list[Thumbnail]


class BrowseResponse(Struct):
    metadata: Metadata

    @property
    def name(self) -> str:
        return self.metadata.channelMetadataRenderer.title

    @property
    def avatar_url(self) -> str | None:
        thumbnails = self.metadata.channelMetadataRenderer.avatar.thumbnails
        return thumbnails[0].url if thumbnails else None

    @property
    def description(self) -> str:
        return self.metadata.channelMetadataRenderer.description
