"""分享页不展示的视频, 改从抖音网页版读取作品详情

部分视频的分享页只返回 h265_video 而不给数据, 网页版可以正常打开, 不需要登录。
"""

import asyncio
from urllib.parse import parse_qs, urlparse

import msgspec
from astrbot.api import logger

from ...exception import ParseException
from .video import VideoData

DETAIL_PATH = "/aweme/v1/web/aweme/detail/"
TIMEOUT = 30


def _is_detail(response, vid: str) -> bool:
    url = urlparse(response.url)
    return (
        (url.hostname or "").endswith(".douyin.com")
        and url.path == DETAIL_PATH
        and parse_qs(url.query).get("aweme_id") == [vid]
    )


async def _skip_media(route) -> None:
    """只要接口数据, 不下载页面里的视频和图片"""
    if route.request.resource_type in ("media", "image", "font"):
        await route.abort()
    else:
        await route.continue_()


async def _fetch(parser, vid: str) -> VideoData:
    options = {"locale": "zh-CN"}
    if parser.proxy:
        options["proxy"] = {"server": parser.proxy}
    async with parser.html_renderer.browser_context(**options) as context:
        page = await context.new_page()
        await page.route("**/*", _skip_media)
        # 接口要带网页 SDK 的签名, 直接取页面自己发出的那次请求
        async with page.expect_response(
            lambda r: _is_detail(r, vid), timeout=TIMEOUT * 1000
        ) as event:
            await page.goto(
                f"https://www.douyin.com/video/{vid}",
                wait_until="domcontentloaded",
                timeout=TIMEOUT * 1000,
            )
        payload = await (await event.value).json()
    detail = payload.get("aweme_detail") or {}
    if str(detail.get("aweme_id")) != vid:
        raise ValueError("作品详情未返回对应作品")
    return msgspec.convert(detail, type=VideoData)


async def load_video_data(parser, vid: str) -> VideoData:
    try:
        # 首次使用要下载浏览器, 下载在后台继续, 不让用户干等
        await parser.html_renderer.wait_ready()
        async with asyncio.timeout(TIMEOUT + 5):
            return await _fetch(parser, vid)
    except ParseException:
        raise
    except Exception as e:
        logger.warning(f"[抖音] 网页版详情读取失败 {vid}: {type(e).__name__}: {e}")
        raise ParseException(
            "分享页不提供这条视频，网页版也读取失败，请稍后重试"
        ) from e
