"""供其他插件调用的接口

返回值都是普通的 dict / list, 调用方不需要导入本插件的任何类型。
出错时抛出 ParseException, message 可以直接展示给用户。
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from .data import (
    AudioContent,
    DynamicContent,
    FileContent,
    GraphicsContent,
    ImageContent,
    MediaContent,
    TextContent,
    VideoContent,
)
from .exception import DownloadException, ParseException
from .search import SEARCHERS, search

SERVICE_ID = "media-parser"

_MEDIA_TYPES = {
    VideoContent: "video",
    AudioContent: "audio",
    ImageContent: "image",
    GraphicsContent: "image",
    DynamicContent: "live_photo",
    FileContent: "file",
}


class MediaParserService(Protocol):
    """媒体链接解析与搜索, 方法失败时抛出异常, 其文字可以直接展示给用户"""

    async def list_platforms(self) -> list[dict[str, Any]]:
        """已启用的平台: name、display_name、searchable"""
        ...

    async def search(
        self, keyword: str, platform: str = "", page: int = 1
    ) -> list[dict[str, Any]]:
        """按关键词搜索, 平台留空用默认平台"""
        ...

    async def parse(self, text: str) -> dict[str, Any]:
        """解析文本里的第一个链接并下载媒体"""
        ...


class ParserApi:
    def __init__(self, plugin):
        self._plugin = plugin

    async def list_platforms(self) -> list[dict[str, Any]]:
        parsers = {p.platform.name: p for p in self._plugin.parser_map.values()}
        return [
            {
                "name": name,
                "display_name": parser.platform.display_name,
                "searchable": name in SEARCHERS,
            }
            for name, parser in parsers.items()
        ]

    async def search(
        self, keyword: str, platform: str = "", page: int = 1
    ) -> list[dict[str, Any]]:
        parser = self._plugin.search_parser(platform)
        return [
            {
                "title": item.title,
                "url": item.url,
                "cover": item.cover,
                "author": item.author,
                "duration": item.duration,
                "stats": item.stats,
                "timestamp": item.timestamp,
            }
            for item in await search(parser, keyword, page)
        ]

    async def parse(self, text: str) -> dict[str, Any]:
        """media 里下载失败的项没有 path, 带 error; 文件在缓存目录, 需要长期保存请自行复制"""
        parser, result = await self._parse(text)
        contents = [
            *result.contents,
            *(result.repost.contents if result.repost else ()),
        ]
        return {
            "platform": parser.platform.name,
            "title": result.title or "",
            "text": result.text or "",
            "author": result.author.name if result.author else "",
            "url": result.url or "",
            "timestamp": result.timestamp,
            "media": await _describe(contents),
            # 评论区等附加图片
            "extras": await _describe(
                [c for group in result.extra_groups for c in group.contents]
            ),
        }

    async def parse_and_send(self, event: Any, text: str) -> bool:
        """解析并按用户配置把结果发到 event 所在的会话

        事件对象不能跨插件服务传递, 这个方法只能通过插件实例的 api 属性调用。
        """
        parser, result = await self._parse(text)
        return await self._plugin.send_result(event, parser, result)

    async def _parse(self, text: str):
        matched = self._plugin._match_link(text)
        if matched is None:
            raise ParseException("没有匹配到已启用的链接解析器")
        keyword, searched = matched
        parser = self._plugin.parser_map[keyword]
        try:
            return parser, await parser.parse(keyword, searched)
        except ParseException:
            raise
        except Exception as e:
            raise ParseException(f"解析失败: {str(e) or type(e).__name__}") from e


async def _describe(contents: list[MediaContent]) -> list[dict[str, Any]]:
    async def one(content: MediaContent) -> dict[str, Any]:
        if isinstance(content, TextContent):
            return {"type": "text", "text": content.text}
        item: dict[str, Any] = {"type": _MEDIA_TYPES.get(type(content), "file")}
        if text := getattr(content, "text", None):
            item["text"] = text
        if duration := getattr(content, "duration", None):
            item["duration"] = duration
        try:
            item["path"] = str(await content.get_path())
        except DownloadException as e:
            item["error"] = e.message
        return item

    return list(await asyncio.gather(*map(one, contents)))


def provide(context, api: ParserApi) -> bool:
    """在 AstrBot 的插件服务里登记接口, 旧版本没有这个机制时返回 False"""
    try:
        from astrbot.api.star import service_contract
    except ImportError:
        return False
    if not hasattr(MediaParserService, "__astrbot_service_id__"):
        service_contract(SERVICE_ID)(MediaParserService)
    context.service.provide((MediaParserService, api))
    return True
