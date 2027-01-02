"""评论区卡片顶部的作品信息: 大封面、作者和互动数据, 模板见 work_hero.html"""

import asyncio
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from PIL import Image

from .data import VideoContent
from .html_render import image_data_uri
from .utils import fmt_count

Stat = tuple[str, str, int | str | None]
"""一项互动数据: (图标名, 名称, 数值), 图标见 bili_icons.html"""

COVER_TIMEOUT = 60
"""封面常常就是正文原图, 正文又先于评论卡片发送, 多等一会儿不会拖慢正文"""

LEADING_COVER_TIMEOUT = 30
"""卡片先于正文发送的平台 (推特、小红书) 少等一会儿, 免得封面卡住时视频也发不出去"""


def build_work(
    parser,
    contents,
    *,
    avatar: Path | asyncio.Task | None = None,
    timestamp: int | None = None,
    stats: Sequence[Stat] = (),
) -> dict:
    """封面以外的作品信息, avatar 要在渲染前用 load_picture 换成内联图片"""
    date = datetime.fromtimestamp(timestamp, parser.cfg.timezone) if timestamp else None
    return {
        "avatar": avatar,
        "date": date.strftime("%Y-%m-%d %H:%M") if date else "",
        "duration": _duration(contents),
        "stats": _format_stats(stats),
    }


def _format_stats(stats: Sequence[Stat]) -> list[tuple[str, str, str]]:
    """数字缩写成「1.2万」; 平台没给或给 0 的项不显示"""
    rows = []
    for icon, label, value in stats:
        text = str(value or "").strip()
        if text.isdecimal():
            text = fmt_count(int(text)) if int(text) else ""
        if text:
            rows.append((icon, label, text))
    return rows


def _duration(contents) -> str:
    """作品里第一条视频的时长"""
    seconds = next(
        (c.duration for c in contents if isinstance(c, VideoContent) and c.duration), 0
    )
    if not seconds:
        return ""
    minutes, second = divmod(round(seconds), 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour}:{minute:02}:{second:02}" if hour else f"{minute}:{second:02}"


async def load_picture(source, timeout: float = 10) -> tuple[str, bool] | None:
    """返回 (内联图片, 是否竖图), 没有图片或下载失败时返回 None"""
    if not source:
        return None
    try:
        if not isinstance(source, Path):
            # 同时是正文图片的下载任务, 这里超时不能把它一起取消
            source = await asyncio.wait_for(asyncio.shield(source), timeout)
        return await asyncio.to_thread(_inline, source)
    except Exception:  # noqa: BLE001 - 没有封面不影响评论
        return None


def _inline(path: Path) -> tuple[str, bool] | None:
    with Image.open(path) as img:
        tall = img.height > img.width
    uri = image_data_uri(path)
    return (uri, tall) if uri else None
