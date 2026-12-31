"""搜索结果列表卡片"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from ..comment_card import STYLES, CardStyle
from ..html_render import image_data_uri
from .item import SearchItem
from .session import SearchSession

TEMPLATE = "search_list.html"
_BRANDS = {
    "bilibili": CardStyle("#FB7299", "#FFF0F4"),
    "youtube": CardStyle("#FF0033", "#FFECEF"),
    "xhs": CardStyle("#FF2442", "#FFEEF1"),
}


def _date(parser, timestamp: int | None) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp, parser.cfg.timezone).strftime("%Y-%m-%d")


async def render(
    session: SearchSession, items: list[SearchItem], *, mention: bool = False
) -> Path:
    parser = session.parser
    referer = parser.headers.get("Referer") or parser.headers.get("referer")

    async def cover(item: SearchItem) -> str | None:
        if not item.cover:
            return None
        try:
            path = await asyncio.wait_for(
                parser.downloader.download_img(
                    item.cover,
                    headers={"Referer": referer} if referer else {},
                    proxy=parser.proxy,
                ),
                10,
            )
            return await asyncio.to_thread(image_data_uri, path)
        except Exception:  # noqa: BLE001 - 缺封面不影响选择
            return None

    covers = await asyncio.gather(*map(cover, items))
    name = parser.platform.name
    return await parser.html_renderer.render_cached(
        TEMPLATE,
        {
            "width": 640,
            "style": _BRANDS.get(name) or STYLES[name],
            "platform": parser.platform.display_name,
            "keyword": session.keyword,
            "page": session.page,
            "hint": session.hint(mention),
            # 个别封面缺失时留出同样大小的位置; 整页都没有封面的平台不留
            "boxed": any(item.cover for item in items),
            "items": [
                {
                    "index": index,
                    "title": item.title,
                    "author": item.author,
                    "duration": item.duration,
                    "meta": " · ".join(
                        s for s in (*item.stats, _date(parser, item.timestamp)) if s
                    ),
                    "cover": image,
                }
                for index, (item, image) in enumerate(
                    zip(items, covers), session.first_index
                )
            ],
        },
        f"search_{name}",
    )


def as_text(
    session: SearchSession, items: list[SearchItem], *, mention: bool = False
) -> str:
    """出图失败时的文字版"""
    lines = [f"{session.parser.platform.display_name}搜索「{session.keyword}」"]
    for index, item in enumerate(items, session.first_index):
        title = item.title if len(item.title) <= 60 else f"{item.title[:60]}…"
        lines.append(f"{index}. {title}" + (f" - {item.author}" if item.author else ""))
    lines.append(session.hint(mention))
    return "\n".join(lines)
