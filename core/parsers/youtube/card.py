"""油管视频卡片: 封面 + 标题 + 频道 / 订阅数 + 点赞评论 + 观看数日期简介框, 热评接在下面"""

from __future__ import annotations

import asyncio
from asyncio import Task
from pathlib import Path

from astrbot.api import logger

from ...data import ImageContent
from ...download import VideoInfo
from ...exception import DownloadLimitException
from ...html_render import image_data_uri
from ...translate import translate
from ...work_card import LEADING_COVER_TIMEOUT
from ..bilibili.common import fmt_count, fmt_duration, settle_path
from ..native_translate import youtube_video


class YouTubeCardRenderer:
    WIDTH = 720
    TEMPLATE = "yt_video.html"
    DESC_TRANSLATE_CHARS = 600

    def __init__(self, parser):
        self.parser = parser

    def build(
        self,
        info: VideoInfo,
        avatar: Path | Task[Path] | None,
        cover: Path | Task[Path] | None,
        fetch_comments=None,
    ) -> ImageContent:
        """fetch_comments: 取评论的异步函数, 不给就只画视频信息"""
        task = asyncio.create_task(
            self._render(info, avatar, cover, fetch_comments), name="yt_card"
        )
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return ImageContent(task)

    async def _render(self, info: VideoInfo, avatar, cover, fetch_comments) -> Path:
        try:
            desc = info.description.strip()
            comments = (
                asyncio.create_task(
                    self.parser.comment_service.inline_context(fetch_comments)
                )
                if fetch_comments
                else None
            )
            avatar_path, cover_path, translated = await asyncio.gather(
                settle_path(avatar),
                settle_path(cover, LEADING_COVER_TIMEOUT),
                # 卡片只展示简介开头, 后面多半是频道链接, 不必整段翻
                translate(
                    [info.title, desc[: self.DESC_TRANSLATE_CHARS]],
                    self.parser.mycfg,
                    youtube_video(self.parser, info.id, self.DESC_TRANSLATE_CHARS),
                ),
            )
            context = await asyncio.to_thread(
                self._context, info, avatar_path, cover_path
            )
            context["title_translation"], context["desc_translation"] = translated
            if comments:
                # 视频卡片的 comments 是评论数, 评论列表另放一层免得互相覆盖
                context["comment_section"] = await comments
            return await self.parser.html_renderer.render_cached(
                self.TEMPLATE, context, f"yt_video_{info.id or 'card'}"
            )
        except Exception as e:
            logger.warning(f"[油管] 卡片渲染失败 ({type(e).__name__}): {str(e)[:200]}")
            raise DownloadLimitException("油管卡片渲染失败") from e

    def _context(self, info: VideoInfo, avatar_path, cover_path) -> dict:
        date = info.upload_date or ""
        url = info.webpage_url or ""
        return {
            "width": self.WIDTH,
            "cover": image_data_uri(cover_path),
            "avatar": image_data_uri(avatar_path),
            "shorts": "/shorts/" in url,
            "duration": fmt_duration(info.duration).removeprefix("0"),
            "title": info.title,
            "channel": info.channel,
            "verified": bool(info.channel_is_verified),
            "subscribers": f"{fmt_count(info.channel_follower_count)}位订阅者"
            if info.channel_follower_count
            else info.uploader_id or "",
            "likes": fmt_count(info.like_count) if info.like_count else "",
            "comments": fmt_count(info.comment_count) if info.comment_count else "",
            "views": f"{fmt_count(info.view_count)}次观看"
            if info.view_count is not None
            else "",
            "date": f"{date[:4]}年{int(date[4:6])}月{int(date[6:])}日"
            if len(date) == 8
            else "",
            "desc": info.description.strip(),
            "url": url.removeprefix("https://").removeprefix("www."),
        }
