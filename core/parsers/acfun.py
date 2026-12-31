import asyncio
import json
import re
import time
from html import unescape
from pathlib import Path
from typing import ClassVar

import aiofiles
from aiohttp import ClientError

from astrbot.api import logger

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..cookie import CookieJar
from ..download import Downloader
from ..exception import DownloadException, ParseException
from ..utils import safe_unlink
from ._post import pick_video
from ..work_card import Stat
from .base import BaseParser, Platform, handle
from .comments import acfun as acfun_comments


class AcfunParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="acfun", display_name="A站")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.acfun
        self.headers.update({"referer": "https://www.acfun.cn/"})
        self.cookiejar = CookieJar(config, self.mycfg, domain="acfun.cn")
        if self.cookiejar.cookies_str:
            self.headers["cookie"] = self.cookiejar.cookies_str
        self.comment_service = CommentCardService(self)

    @handle("acfun.cn", r"(?:ac=|/ac)(?P<acid>\d+)")
    async def _parse(self, searched: re.Match[str]):
        acid = int(searched.group("acid"))
        url = f"https://www.acfun.cn/v/ac{acid}"

        (
            m3u8_url,
            title,
            description,
            author,
            upload_time,
            cover_url,
            duration,
            stats,
        ) = await self.parse_video_info(url)
        author = self.create_author(author) if author else None

        # 2024-12-1 -> timestamp
        try:
            timestamp = int(time.mktime(time.strptime(upload_time, "%Y-%m-%d")))
        except ValueError:
            timestamp = None
        text = f"简介: {description}"

        # 下载视频
        video_task = asyncio.create_task(self.download_video(m3u8_url, acid))

        result = self.result(
            title=title,
            text=text,
            author=author,
            timestamp=timestamp,
            contents=[self.create_video_content(video_task, cover_url, duration)],
        )
        return self.comment_service.attach(
            result, acid, lambda: acfun_comments.fetch(self, acid), stats=stats
        )

    @handle(
        "acfun.cn/communityCircle/moment",
        r"acfun\.cn/communityCircle/moment/(?P<moment_id>\d+)",
    )
    async def _parse_moment(self, searched: re.Match[str]):
        from .acfun_moment import parse_moment

        return await parse_moment(self, searched.group("moment_id"))

    async def parse_video_info(
        self, url: str
    ) -> tuple[str, str, str, str, str, str | None, float, list[Stat]]:
        """解析acfun链接获取详细信息

        Args:
            url (str): 链接

        Returns:
            tuple: (m3u8_url, title, description, author, upload_time, cover_url,
                duration, stats)
        """

        # 拼接查询参数
        url = f"{url}?quickViewId=videoInfo_new&ajaxpipe=1"

        async with self.session.get(url, headers=self.headers) as resp:
            if resp.status >= 400:
                raise ClientError(f"HTTP {resp.status}")
            raw = await resp.text()

        matched = re.search(r"window\.videoInfo =(.*?)</script>", raw)
        if not matched:
            raise ParseException("解析 acfun 视频信息失败")
        json_str = str(matched.group(1))
        json_str = json_str.replace('\\\\"', '\\"').replace('\\"', '"')
        video_info = json.loads(json_str)

        title = video_info.get("title", "")
        # 简介带 <br/>, 其中的 & 还转义了两层
        description = re.sub(
            r"(?:\\r|\s)*<br\s*/?>", "\n", video_info.get("description") or ""
        )
        description = unescape(unescape(description))
        author = video_info.get("user", {}).get("name", "")
        upload_time = video_info.get("createTime", "")

        ks_play_json = video_info["currentVideoInfo"]["ksPlayJson"]
        ks_play = json.loads(ks_play_json)
        representations = ks_play["adaptationSet"][0]["representation"]
        # 老视频可能只有三档甚至更少，按分辨率挑而不是按位置取
        stream = pick_video(representations, self.cfg.max_size)
        if stream is None:
            raise ParseException("A站没有返回可用的视频")
        m3u8_url = stream["url"]

        cover_url = video_info.get("coverUrl") or None
        duration = (video_info["currentVideoInfo"].get("durationMillis") or 0) / 1000
        stats: list[Stat] = [
            ("play", "播放", video_info.get("viewCount")),
            ("danmaku", "弹幕", video_info.get("danmakuCount")),
            ("like", "点赞", video_info.get("likeCount")),
            ("coin", "香蕉", video_info.get("bananaCount")),
            ("favorite", "收藏", video_info.get("stowCount")),
            ("share", "分享", video_info.get("shareCount")),
            ("reply", "评论", video_info.get("commentCount")),
        ]
        return (
            m3u8_url,
            title,
            description,
            author,
            upload_time,
            cover_url,
            duration,
            stats,
        )

    async def download_video(self, m3u8s_url: str, acid: int) -> Path:
        """下载acfun视频

        Args:
            m3u8s_url (str): m3u8链接
            acid (int): acid

        Returns:
            Path: 下载的mp4文件
        """

        m3u8_full_urls = await self._parse_m3u8(m3u8s_url)
        video_file = self.cfg.cache_dir / f"acfun_{acid}.mp4"
        if video_file.exists():
            return video_file

        try:
            async with aiofiles.open(video_file, "wb") as f:
                with self.downloader.get_progress_bar(video_file.name) as bar:
                    total = 0
                    for url in m3u8_full_urls:
                        async with self.session.get(url, headers=self.headers) as resp:
                            if resp.status >= 400:
                                raise ClientError(f"{resp.status} {resp.reason}")
                            async for chunk in resp.content.iter_chunked(1024 * 1024):
                                await f.write(chunk)
                                total += len(chunk)
                                bar.update(len(chunk))
                                if total > self.cfg.max_size:  # 大小截断
                                    break
                        if total > self.cfg.max_size:
                            break

        except ClientError:
            await safe_unlink(video_file)
            logger.exception("视频下载失败")
            raise DownloadException("视频下载失败")
        return video_file

    async def _parse_m3u8(self, m3u8_url: str):
        """解析m3u8链接

        Args:
            m3u8_url (str): m3u8链接

        Returns:
            list[str]: 视频链接
        """
        async with self.session.get(m3u8_url, headers=self.headers) as resp:
            if resp.status >= 400:
                raise ClientError(f"{resp.status} {resp.reason}")
            m3u8_file = await resp.text()
        # 分离ts文件链接
        raw_pieces = re.split(r"\n#EXTINF:.{8},\n", m3u8_file)
        # 过滤头部\
        m3u8_relative_links = raw_pieces[1:]

        # 修改尾部 去掉尾部多余的结束符
        patched_tail = m3u8_relative_links[-1].split("\n")[0]
        m3u8_relative_links[-1] = patched_tail

        # 完整链接，直接加 m3u8Url 的通用前缀
        m3u8_prefix = "/".join(m3u8_url.split("/")[0:-1])
        m3u8_full_urls = [f"{m3u8_prefix}/{d}" for d in m3u8_relative_links]

        return m3u8_full_urls
