"""Instagram 单条快拍, 需要登录 Cookie"""

from __future__ import annotations

from pathlib import PurePosixPath
from urllib.parse import urlparse

from ..data import ImageContent, MediaContent
from ..exception import ParseException

VIDEO_SUFFIXES = (".mp4", ".m4v", ".mov", ".webm")


async def parse_story(parser, user: str, story_id: str):
    if not parser.cookiejar.cookie_file.exists():
        raise ParseException("快拍需要登录才能查看，请先配置 Instagram Cookie")
    url = f"https://www.instagram.com/stories/{user}/{story_id}/"
    try:
        # merged: 直接给出音画合一的视频直链
        media_urls = await parser._gallery_dl_image_urls(
            url, "-o", "extractor.instagram.videos=merged"
        )
    except ParseException as e:
        raise ParseException("快拍已过期、不存在，或 Cookie 已失效") from e

    contents: list[MediaContent] = []
    for index, media_url in enumerate(media_urls, 1):
        suffix = PurePosixPath(urlparse(media_url).path).suffix.lower()
        name = f"ig_story_{story_id}_{index}{suffix}"
        if suffix in VIDEO_SUFFIXES:
            contents.append(parser.create_video_content(media_url, video_name=name))
        else:
            contents.append(
                ImageContent(
                    parser.downloader.download_img(
                        media_url,
                        img_name=name,
                        headers=parser.headers,
                        proxy=parser.proxy,
                    )
                )
            )
    return parser.result(
        title="快拍", author=parser.create_author(user), contents=contents, url=url
    )
