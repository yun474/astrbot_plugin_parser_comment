"""实况图集: 按平台配置决定合成一条视频、逐条发送, 还是只发静态图

解析器把图集整理成 GalleryItem 列表交给 build_gallery(), 拿回媒体列表。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from astrbot.api import logger

from .data import MediaContent
from .exception import DownloadException, ParseException
from .gallery_video import merge_gallery_video


@dataclass(slots=True)
class GalleryItem:
    """图集里的一项, 链接可以是单个, 也可以是同一资源的多个镜像 (首个为主链)"""

    image: str | Sequence[str]
    video: str | Sequence[str] | None = None
    """实况片段, 静态图留空"""
    width: int = 0
    height: int = 0


async def build_gallery(
    parser,
    items: list[GalleryItem],
    *,
    music_url: str | Sequence[str] | None = None,
    merge_stills: bool = False,
    headers: dict[str, str] | None = None,
) -> list[MediaContent]:
    """返回按原顺序排列的媒体

    Args:
        music_url: 作品配乐, 合成视频时循环铺底
        merge_stills: 没有实况的纯静态图集也合成视频 (有配乐或满三张时)
    """
    headers = headers or parser.headers
    images = [item.image for item in items if item.image]
    live_on = parser.mycfg.live_photo_enable is not False
    has_live = live_on and any(item.video for item in items)
    want_merge = (
        parser.mycfg.live_photo_merge_video is not False
        if has_live
        else merge_stills and len(items) >= 2
    )
    if not has_live and not want_merge:
        return parser.create_image_contents(images, headers=headers)

    contents: list[MediaContent] = []
    for item in items:
        if live_on and item.video:
            contents += parser.create_dynamic_contents([item.video], headers=headers)
        else:
            contents += parser.create_image_contents([item.image], headers=headers)
    if not want_merge:
        return contents

    label = parser.platform.display_name
    music_path = None
    if music_url:
        url, backups = parser._split_mirrors(music_url)
        try:
            music_path = await parser.downloader.download_audio(
                url, headers=headers, proxy=parser.proxy, backup_urls=backups
            )
        except DownloadException as e:
            logger.warning(f"[{label}] 原配乐下载失败: {e}")
    if not has_live and len(items) == 2 and music_path is None:
        return contents

    try:
        video = await merge_gallery_video(
            parser.cfg,
            contents,
            music_path=music_path,
            platform=parser.platform.name,
            label=label,
            landscape=all(item.width > item.height > 0 for item in items),
        )
    except ParseException as e:
        # 缺 FFmpeg 或个别片段下载失败时改发静态图, 内容不丢也不会刷屏
        logger.warning(f"[{label}] {e.message}，改发静态图")
        return parser.create_image_contents(images, headers=headers)
    if images:
        # 首图当视频封面, 默认卡片和评论区缩略图都用得上
        video.cover = parser.create_image_contents(images[:1], headers=headers)[
            0
        ].path_task
    return [video]
