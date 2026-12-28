"""微信公众号文章和图片帖"""

from __future__ import annotations

import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from aiohttp import ClientTimeout
from bs4 import BeautifulSoup, Tag

from ..config import PluginConfig
from ..data import Platform
from ..download import Downloader
from ..exception import ParseException
from ._post import Part, Picture, build_post, pick_video, split_article
from .base import BaseParser, handle

MAX_PAGE = 10 * 1024 * 1024
"""页面自带大量脚本, 普通文章也有 3~5 MB"""
PAGE_TIMEOUT = 40


class WechatArticleParser(BaseParser):
    platform: ClassVar[Platform] = Platform(
        name="wechat_article", display_name="公众号"
    )

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Referer": "https://mp.weixin.qq.com/",
            }
        )

    @handle("mp.weixin.qq.com/s", r"mp\.weixin\.qq\.com/s/(?P<sid>[\w-]{10,})")
    @handle(
        "mp.weixin.qq.com/s?",
        r"mp\.weixin\.qq\.com/s\?(?P<query>[^\s#\"'<>]*__biz=[^\s#\"'<>]+)",
    )
    async def _parse(self, searched: re.Match[str]):
        groups = searched.groupdict()
        if sid := groups.get("sid"):
            url = f"https://mp.weixin.qq.com/s/{sid}"
        else:
            url = f"https://mp.weixin.qq.com/s?{self._clean_query(groups['query'])}"
        return self.parse_page(await self._fetch(url), url)

    @staticmethod
    def _clean_query(raw: str) -> str:
        """只留定位文章的参数, 去掉分享者信息"""
        query = parse_qs(unescape(raw))
        return urlencode(
            {k: query[k][0] for k in ("__biz", "mid", "idx", "sn") if k in query}
        )

    async def _fetch(self, url: str) -> str:
        async with self.session.get(
            url,
            headers=self.headers,
            allow_redirects=False,
            timeout=ClientTimeout(total=max(PAGE_TIMEOUT, self.cfg.common_timeout)),
        ) as resp:
            if 300 <= resp.status < 400:
                raise ParseException("公众号要求验证，请在微信里打开")
            if resp.status >= 400:
                raise ParseException(f"文章打不开，HTTP {resp.status}")
            chunks, size = [], 0
            async for chunk in resp.content.iter_chunked(256 * 1024):
                size += len(chunk)
                if size > MAX_PAGE:
                    raise ParseException("文章页面过大，已停止读取")
                chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")

    def parse_page(self, page: str, url: str):
        soup = BeautifulSoup(page, "html.parser")
        start = page.find("window.cgiDataNew")
        data = page[start : page.find("</script>", start)] if start >= 0 else ""

        title = self._meta(soup, "og:title") or js_string(data, "title")
        body = soup.find(id="js_content")
        if isinstance(body, Tag):
            videos = {
                v.get("video_id"): v
                for v in js_array(data, "video_page_infos")
                if isinstance(v, dict)
            }
            parts = split_article(
                body,
                base_url=url,
                allow_image=self._is_article_image,
                embed=lambda tag: self._embed_video(tag, videos),
            )
            name = soup.find(id="js_name")
            author = name.get_text(strip=True) if isinstance(name, Tag) else ""
            created = re.search(r'var ct\s*=\s*"(\d{9,})"', page)
        else:
            parts = self._picture_post(data)
            author = js_string(data, "nick_name")
            created = re.search(r"ori_create_time:\s*'(\d{9,})'", data)
        if not parts:
            raise ParseException(self._failure(soup))
        return build_post(
            self,
            title=title,
            url=url,
            parts=parts,
            author=author,
            timestamp=int(created.group(1)) if created else None,
        )

    @staticmethod
    def _meta(soup: BeautifulSoup, name: str) -> str:
        tag = soup.find("meta", property=name)
        return str(tag.get("content") or "").strip() if isinstance(tag, Tag) else ""

    @staticmethod
    def _failure(soup: BeautifulSoup) -> str:
        """文章被删或违规时页面上有一句说明"""
        tag = soup.find(class_=re.compile(r"weui-msg__title|global_error_msg"))
        reason = tag.get_text(" ", strip=True) if isinstance(tag, Tag) else ""
        return reason[:80] or "没有读到文章内容，可能已被删除"

    @staticmethod
    def _is_article_image(url: str) -> bool:
        host = urlparse(url).hostname or ""
        return host.endswith((".qpic.cn", ".qlogo.cn"))

    @staticmethod
    def _picture_post(data: str) -> list[Part]:
        text = js_string(data, "content_noencode")
        parts: list[Part] = [text] if text.strip() else []
        parts.extend(
            Picture(item["cdn_url"])
            for item in js_array(data, "picture_page_info_list")
            if isinstance(item, dict) and item.get("cdn_url")
        )
        return parts

    def _embed_video(self, tag: Tag, videos: dict[str, dict]) -> Part | None:
        video_id = tag.get("data-mpvid")
        if tag.name != "iframe" or not video_id:
            return None
        streams = [
            {**s, "size": s.get("filesize")}
            for s in videos.get(str(video_id), {}).get("mp_video_trans_info") or []
        ]
        stream = pick_video(streams, self.cfg.prefer_video_size)
        if stream is None:
            return "［视频请打开原文观看］"
        return self.create_video_content(
            re.sub(r"^http:", "https:", stream["url"]),
            unquote(str(tag.get("data-cover") or "")) or None,
            int(stream.get("duration_ms") or 0) / 1000,
            video_name=f"{video_id}_{stream.get('format_id') or 0}.mp4",
        )


# 页面数据是 JS 对象: 键不带引号, 数字写成 '123' * 1, 字符串里有 \x26 转义

_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|(.))", re.DOTALL)
_CONTROL = {"n": "\n", "r": "", "t": " "}


def _js_unescape(raw: str) -> str:
    text = _ESCAPE.sub(
        lambda m: (
            chr(int(m[1] or m[2], 16)) if m[1] or m[2] else _CONTROL.get(m[3], m[3])
        ),
        raw,
    )
    # 链接里的 & 会被转义两层
    return unescape(unescape(text))


def js_string(data: str, name: str) -> str:
    """取第一个同名字段的字符串值"""
    matched = re.search(rf"\b{name}:\s*'((?:[^'\\]|\\.)*)'", data)
    return _js_unescape(matched[1]) if matched else ""


def js_array(data: str, name: str) -> list[Any]:
    """取第一个同名字段的数组值"""
    matched = re.search(rf"\b{name}:\s*(?=\[)", data)
    return _js_value(data, matched.end())[0] if matched else []


_SPACE = re.compile(r"\s*")
_STRING = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"", re.DOTALL)
_KEY = re.compile(r"\s*['\"]?([\w$]+)['\"]?\s*:")
_REST = re.compile(r"[^,\[\]{}'\"]*")


def _js_value(data: str, pos: int) -> tuple[Any, int]:
    """读一个 JS 字面量, 返回值和结束位置; 字符串后面的运算忽略"""
    pos = _SPACE.match(data, pos).end()
    if pos >= len(data):
        raise ParseException("公众号页面数据不完整")
    if data[pos] in "[{":
        is_list = data[pos] == "["
        value: Any = [] if is_list else {}
        pos = _SPACE.match(data, pos + 1).end()
        while pos < len(data) and data[pos] not in "]}":
            if is_list:
                item, pos = _js_value(data, pos)
                value.append(item)
            else:
                key = _KEY.match(data, pos)
                if key is None:
                    raise ParseException("公众号页面数据格式有变化")
                value[key[1]], pos = _js_value(data, key.end())
            if pos < len(data) and data[pos] == ",":
                pos += 1
            pos = _SPACE.match(data, pos).end()
        pos += 1
    elif string := _STRING.match(data, pos):
        value, pos = _js_unescape(string[1] or string[2] or ""), string.end()
    else:
        value = None
    return value, _REST.match(data, pos).end()
