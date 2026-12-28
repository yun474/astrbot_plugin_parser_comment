import re
from typing import ClassVar

from ..config import PluginConfig
from ..cookie import CookieJar
from ..data import Author, Platform, VideoContent
from ..download import Downloader
from .base import BaseParser, handle


class TikTokParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="tiktok", display_name="TikTok")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.headers.update(
            {"Origin": "https://www.tiktok.com", "Referer": "https://www.tiktok.com/"}
        )
        self.mycfg = config.parser.tiktok
        self.cookiejar = CookieJar(config, self.mycfg, "tiktok.com")

    @handle("tiktok.com", r"(www|vt|vm)\.tiktok\.com/[A-Za-z0-9._?%&+\-=/#@]*")
    async def _parse(self, searched: re.Match[str]):
        # 从匹配对象中获取原始URL
        # 匹配结果不带协议头，直接请求会报 InvalidUrlClientError
        url, prefix = f"https://{searched.group(0)}", searched.group(1)

        if prefix in ("vt", "vm") or "/t/" in url:
            url = await self.get_redirect_url(url)
        if "/photo/" in url:
            from .tiktok_photo import parse_photo

            return await parse_photo(self, url)

        # 获取视频信息
        video_info = await self.downloader.ytdlp_extract_info(
            url,
            cookiefile=self.cookiejar.cookie_file,
            headers=self.headers,
            proxy=self.proxy,
        )

        # 下载封面和视频
        cover = self.downloader.download_img(
            url=video_info.thumbnail, headers=self.headers, proxy=self.proxy
        )
        video = self.downloader.ytdlp_download_video(
            url,
            cookiefile=self.cookiejar.cookie_file,
            headers=self.headers,
            proxy=self.proxy,
            format="best",
        )

        return self.result(
            title=video_info.title,
            author=Author(name=video_info.channel),
            contents=[VideoContent(video, cover, duration=video_info.duration)],
            timestamp=video_info.timestamp,
        )
