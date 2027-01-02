"""平台自带的翻译: 推特 (fxtwitter 转接的 Grok 翻译) 和油管 (网页上的「翻译」按钮)

都不需要登录, 也不消耗模型额度。函数的最后一个参数是设置里的目标语言,
没有译文时返回 None。
"""

from __future__ import annotations

import asyncio
import base64
from urllib.parse import quote

from ..translate import Native, needs_translation
from .comments.youtube import CLIENT, find

LANGS = {
    "简体中文": "zh-CN",
    "繁體中文": "zh-TW",
    "English": "en",
    "日本語": "ja",
    "한국어": "ko",
}
TWEET_API = "https://api.fxtwitter.com/2/status/{}"
YOUTUBE_API = "https://www.youtube.com/youtubei/v1/{}?prettyPrint=false"
TRANSLATE_ACTION = 22


async def tweet(parser, tweet_id: str, target: str) -> str | None:
    """推文和回复都按编号翻译"""
    async with parser.session.get(
        TWEET_API.format(tweet_id),
        params={"lang": LANGS[target].lower()},
        headers=parser.headers,
    ) as resp:
        resp.raise_for_status()
        data = await resp.json(content_type=None)
    return ((data.get("status") or {}).get("translation") or {}).get("text")


async def _youtube(parser, endpoint: str, lang: str, body: dict) -> dict:
    async with parser.session.post(
        YOUTUBE_API.format(endpoint),
        json={"context": {"client": {**CLIENT, "hl": lang}}, **body},
        headers=parser.headers,
    ) as resp:
        resp.raise_for_status()
        return await resp.json(content_type=None)


def _varint(value: int) -> bytes:
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _field(number: int, value: str | bytes | int) -> bytes:
    """编码一个 protobuf 字段"""
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    raw = value.encode() if isinstance(value, str) else value
    return _varint(number << 3 | 2) + _varint(len(raw)) + raw


def _translate_action(comment_id: str, text: str, lang: str) -> str:
    """网页点「翻译」时提交的参数: 评论编号、原文和目标语言"""
    params = (
        _field(3, _field(1, _field(1, text))) + _field(2, comment_id) + _field(4, lang)
    )
    action = (
        _field(1, TRANSLATE_ACTION)
        + _field(3, comment_id)
        + _field(5, " ")
        + _field(23, " ")
        + _field(31, params)
    )
    return quote(base64.urlsafe_b64encode(action).decode())


async def youtube_comment(parser, comment: dict, target: str) -> str | None:
    lang = LANGS[target]
    action = _translate_action(comment["id"], comment["message"], lang)
    data = await _youtube(
        parser, "comment/perform_comment_action", lang, {"actions": [action]}
    )
    return (next(find(data, "translatedContent"), None) or {}).get("content")


def youtube_video(parser, video_id: str, max_desc: int | None = None) -> Native:
    """标题 (0) 和简介 (1): 作者或油管提供了目标语言的版本才有译文"""
    task: asyncio.Task | None = None

    async def load(target: str) -> list[str | None]:
        data = await _youtube(parser, "next", LANGS[target], {"videoId": video_id})
        info = next(find(data, "videoPrimaryInfoRenderer"), None) or {}
        runs = (info.get("title") or {}).get("runs") or []
        desc = next(find(data, "attributedDescription"), None) or {}
        texts = [
            "".join(run.get("text") or "" for run in runs),
            (desc.get("content") or "").strip()[:max_desc],
        ]
        # 没有对应语言的版本时接口照样返回原文
        return [t if t and not needs_translation(t, target) else None for t in texts]

    async def native(index: int, target: str) -> str | None:
        nonlocal task
        task = task or asyncio.create_task(load(target))
        return (await task)[index]

    return native
