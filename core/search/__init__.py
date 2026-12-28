"""已有平台的关键词搜索

``search(parser, keyword, page)`` 返回统一的 SearchItem 列表, 选中后把 url 交回
原有的解析流程, 搜索本身不下载任何视频。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from ..exception import ParseException
from . import browser, community, sites
from .item import SearchItem

if TYPE_CHECKING:
    from ..parsers.base import BaseParser

Searcher = Callable[["BaseParser", str, int], Awaitable[list[SearchItem]]]

SEARCHERS: dict[str, Searcher] = {
    "bilibili": sites.bilibili,
    "acfun": sites.acfun,
    "weibo": sites.weibo,
    "youtube": sites.youtube,
    "nga": sites.nga,
    "douyin": browser.douyin,
    "kuaishou": browser.kuaishou,
    "xhs": browser.xhs,
    "zhihu": browser.zhihu,
    "miyoushe": community.miyoushe,
    "taptap": community.taptap,
    "steam": community.steam,
    "pixiv": community.pixiv,
    "lofter": community.lofter,
}

ALIASES: dict[str, str] = {
    "bilibili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "acfun": "acfun",
    "a站": "acfun",
    "weibo": "weibo",
    "微博": "weibo",
    "youtube": "youtube",
    "油管": "youtube",
    "nga": "nga",
    "douyin": "douyin",
    "抖音": "douyin",
    "kuaishou": "kuaishou",
    "快手": "kuaishou",
    "xhs": "xhs",
    "小红书": "xhs",
    "zhihu": "zhihu",
    "知乎": "zhihu",
    "xiaoheihe": "xiaoheihe",
    "小黑盒": "xiaoheihe",
    "shipinhao": "shipinhao",
    "视频号": "shipinhao",
    "miyoushe": "miyoushe",
    "米游社": "miyoushe",
    "taptap": "taptap",
    "steam": "steam",
    "pixiv": "pixiv",
    "p站": "pixiv",
    "lofter": "lofter",
    "老福特": "lofter",
}
"""平台名 (小写) -> 解析器名"""


async def search(parser: BaseParser, keyword: str, page: int = 1) -> list[SearchItem]:
    searcher = SEARCHERS.get(parser.platform.name)
    if searcher is None:
        raise ParseException(f"{parser.platform.display_name}暂不支持搜索")
    try:
        return await searcher(parser, keyword, page)
    except ParseException:
        raise
    except Exception as e:
        raise ParseException(
            f"{parser.platform.display_name}搜索失败，请稍后重试"
        ) from e


__all__ = ["ALIASES", "SEARCHERS", "SearchItem", "search"]
