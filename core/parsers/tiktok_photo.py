"""TikTok 图文帖

yt-dlp 不支持图文, 改用第三方接口 tikwm.com 读取图片列表; 视频不经过这个接口。
接口用法参考 fllesser/nonebot-plugin-parser 的早期 MIT 版本。
"""

from __future__ import annotations

import asyncio

from aiohttp import ClientError

from ..exception import ParseException
from ._post import Picture, build_post, request_json

API = "https://www.tikwm.com/api/"


async def parse_photo(parser, url: str):
    # 分享链接的参数里带有分享者标识, 不发给第三方
    url = url.split("?", 1)[0]
    payload: dict = {}
    for attempt in range(2):
        try:
            payload = await request_json(parser, API, params={"url": url}, headers={})
        except (ClientError, TimeoutError, ParseException) as e:
            raise ParseException("TikTok 图文接口暂不可用，请稍后重试") from e
        # 接口限制每秒一次, 撞上时稍等再试
        if payload.get("code") == 0 or attempt:
            break
        await asyncio.sleep(1.5)
    data = payload.get("data") or {}
    images = [i for i in data.get("images") or [] if i]
    if payload.get("code") != 0 or not images:
        raise ParseException("没有读到图文内容，作品可能已删除或设为私密")
    author = data.get("author") or {}
    return build_post(
        parser,
        title="图文",
        url=url,
        parts=[str(data.get("title") or ""), *map(Picture, images)],
        author=str(author.get("nickname") or author.get("unique_id") or ""),
        timestamp=data.get("create_time"),
    )
