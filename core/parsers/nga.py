import asyncio
import json
import random
import re
import time
from typing import ClassVar
from urllib.parse import urlencode

from aiohttp import ClientError
from bs4 import BeautifulSoup, Tag
from yarl import URL

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..cookie import CookieJar
from ..download import Downloader
from ..exception import ParseException
from .base import BaseParser, Platform, handle
from .comments import nga as nga_comments


class NGAParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="nga", display_name="NGA")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.nga
        self.headers.update(
            {
                "Referer": "https://bbs.nga.cn/",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        # nga.178.com 已整体跳转到 bbs.nga.cn，旧图床 img.nga.178.com 不再可用
        self.base_img_url = "https://img.nga.cn/attachments"
        self.cookiejar = CookieJar(config, self.mycfg, domain="bbs.nga.cn")
        if self.cookiejar.cookies_str:
            self.headers["cookie"] = self.cookiejar.cookies_str
        self.comment_service = CommentCardService(self)

    @staticmethod
    def nga_url(tid: str | int) -> str:
        return f"https://bbs.nga.cn/read.php?tid={tid}"

    def _image_url(self, raw: str) -> str:
        """帖子里的图片可能是 ./ 开头的附件路径，也可能是完整地址"""
        if raw.startswith(("http://", "https://")):
            return re.sub(
                r"^https?://img\.nga\.178\.com/attachments", self.base_img_url, raw
            )
        return f"{self.base_img_url}/{raw.removeprefix('.').lstrip('/')}"

    async def _get_page(self, url: str) -> str:
        """请求 NGA 页面; 访客首次访问会返回 403 和一段设置 guestJs 的脚本, 照做后重试"""
        for attempt in range(2):
            try:
                async with self.session.get(
                    url, headers=self.headers, allow_redirects=True
                ) as resp:
                    # 页面是 GBK，个别帖子夹有非法字节，替换掉而不是整页失败
                    text = await resp.text(errors="replace")
            except ClientError as e:
                raise ParseException(f"请求失败: {e}")
            if resp.status == 200:
                return text
            matched = re.search(r"document\.cookie\s*=\s*['\"]guestJs=([^;'\"]+)", text)
            if attempt or resp.status != 403 or not matched:
                break
            # 首次 403 下发的会话 Cookie 要和 guestJs 一起带上
            self.session.cookie_jar.update_cookies(
                {"guestJs": matched.group(1)}, response_url=URL(url)
            )
            # 等待一小段时间（模拟 JavaScript 的 setTimeout）, 加随机参数避免缓存
            await asyncio.sleep(0.3)
            url = f"{url}{'&' if '?' in url else '?'}rand={random.randint(0, 999)}"
        raise ParseException(f"无法获取页面, HTTP {resp.status}")

    async def get_json(self, path: str, params: dict) -> dict:
        """请求 JSON 版页面, 返回 data 部分"""
        query = urlencode({**params, "__output": 8})
        text = await self._get_page(f"https://bbs.nga.cn/{path}?{query}")
        # 正文里可能夹着未转义的控制字符
        payload = json.loads(text, strict=False)
        if error := payload.get("error"):
            reason = next(iter(error.values()), "") if isinstance(error, dict) else ""
            raise ParseException(f"NGA 返回错误: {reason}")
        return payload.get("data") or {}

    # ("ngabbs.com", r"https?://ngabbs\.com/read\.php\?tid=(?P<tid>\d+)(?:[&#A-Za-z\d=_-]+)?"),
    # ("nga.178.com", r"https?://nga\.178\.com/read\.php\?tid=(?P<tid>\d+)(?:[&#A-Za-z\d=_-]+)?"),
    # ("bbs.nga.cn", r"https?://bbs\.nga\.cn/read\.php\?tid=(?P<tid>\d+)(?:[&#A-Za-z\d=_-]+)?"),
    @handle("ngabbs.com", r"tid=(?P<tid>\d+)")
    @handle("nga.178.com", r"tid=(?P<tid>\d+)")
    @handle("bbs.nga.cn", r"tid=(?P<tid>\d+)")
    async def _parse(self, searched: re.Match[str]):
        # 从匹配对象中获取原始URL
        tid = searched.group("tid")
        url = self.nga_url(tid)
        html = await self._get_page(url)

        # 简单识别是否需要登录或被拦截
        if "需要" in html and ("登录" in html or "请登录" in html):
            raise ParseException("页面可能需要登录后访问")

        # 使用 BeautifulSoup 解析 HTML
        soup = BeautifulSoup(html, "html.parser")

        # 提取 title - 从 postsubject0
        title = None
        title_tag = soup.find(id="postsubject0")
        if title_tag and isinstance(title_tag, Tag):
            title = title_tag.get_text(strip=True)

        # 提取作者 - 先从 postauthor0 标签提取 uid，再从 JavaScript 中查找用户名
        author = None
        author_tag = soup.find(id="postauthor0")
        if author_tag and isinstance(author_tag, Tag):
            # 从 href 属性中提取 uid: href="nuke.php?func=ucp&uid=24278093"
            href = author_tag.get("href", "")
            uid_match = re.search(r"[?&]uid=(\d+)", str(href))
            if uid_match:
                uid = uid_match.group(1)
                # 从 JavaScript 的 commonui.userInfo.setAll() 中查找对应用户名
                script_pattern = r"commonui\.userInfo\.setAll\s*\(\s*(\{.*?\})\s*\)"
                script_match = re.search(script_pattern, html, re.DOTALL)
                if script_match:
                    try:
                        user_info_json = script_match.group(1)
                        user_info = json.loads(user_info_json)
                        # 使用提取的 uid 查找用户名
                        if uid in user_info:
                            author = user_info[uid].get("username")
                    except (json.JSONDecodeError, KeyError):
                        # JSON 解析失败或数据结构不符合预期,保持 author 为 None
                        pass
        author = self.create_author(author) if author else None
        # 提取时间 - 从第一个帖子的 postdate0
        timestamp = None
        time_tag = soup.find(id="postdate0")
        if time_tag and isinstance(time_tag, Tag):
            timestr = time_tag.get_text(strip=True)
            timestamp = int(time.mktime(time.strptime(timestr, "%Y-%m-%d %H:%M")))

        # 提取文本 - postcontent0
        text = None
        content_tag = soup.find(id="postcontent0")
        contents = []
        if content_tag and isinstance(content_tag, Tag):
            text = content_tag.get_text("\n", strip=True)
            # 清理 BBCode 标签并限制长度
            img_urls: list[str] = re.findall(r"\[img\](.*?)\[/img\]", text)
            img_urls = [self._image_url(url.strip()) for url in img_urls]
            contents.extend(self.create_image_contents(img_urls))
            text = self.clean_nga_text(text)

        result = self.result(
            title=title,
            text=text,
            url=url,
            author=author,
            contents=contents,
            timestamp=timestamp,
        )
        return self.comment_service.attach(
            result, tid, lambda: nga_comments.fetch(self, tid)
        )

    @staticmethod
    def clean_nga_text(text: str, max_length: int = 500) -> str:
        rules: list[tuple[str, str, int]] = [
            # 移除图片标签（完整和不完整的）
            (r"\[img\][^\[\]]*\[/img\]", "", 0),
            (r"\[img\][^\[\]]*", "", 0),
            # 处理URL标签，保留链接文本
            (r"\[url=[^\]]*\]([^\[]*?)\[/url\]", r"\1", 0),
            (r"\[url\]([^\[]*?)\[/url\]", r"\1", 0),
            # 移除引用标签
            (r"\[quote\].*?\[/quote\]", "", re.DOTALL),
            # 处理格式标签，保留文本内容（b, i, u）
            (r"\[(b|i|u)\](.*?)\[/\1\]", r"\2", re.DOTALL),
            # 处理带属性的格式标签（color, size）
            (r"\[(color|size)=[^\]]*\](.*?)\[/\1\]", r"\2", re.DOTALL),
            # 移除其他未配对的标签
            (r"\[[^]]+\]", "", 0),
            # 清理空白字符
            (r"\n{3,}", "\n\n", 0),  # 多个换行符压缩为两个
            (r"[ \t]+", " ", 0),  # 多个空格/制表符压缩为一个空格
            (r"\n\s+\n", "\n\n", 0),  # 清理空行中的空白字符
        ]

        for rule in rules:
            pattern, replacement, flags = rule[0], rule[1], rule[2]
            text = re.sub(pattern, replacement, text, flags=flags)

        text = text.strip()

        # 限制文本长度
        if len(text) > max_length:
            text = text[:max_length] + "..."

        return text
