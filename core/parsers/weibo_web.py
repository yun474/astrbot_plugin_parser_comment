"""微博手机网页接口的客户端: 没有登录 Cookie 时自动换取访客身份"""

import asyncio
import re
from time import time
from typing import Any

from aiohttp import ClientSession, ClientTimeout

from ..exception import ParseException

LOGIN_TIP = "微博要求登录，请先扫码登录或在配置里填写微博 Cookie"


class WeiboWebClient:
    HOME = "https://m.weibo.cn/"
    VISITOR = "https://visitor.passport.weibo.cn/visitor/genvisitor2"
    VISITOR_TTL = 3600

    def __init__(self, parser):
        self.parser = parser
        self._visitor = ""
        self._expires = 0.0
        self._lock = asyncio.Lock()

    @property
    def logged_in(self) -> bool:
        return "SUB=" in (self.parser.cookiejar.cookies_str or "")

    async def get(self, path: str, params: dict[str, Any], referer: str = "") -> dict:
        """请求 m.weibo.cn 的 JSON 接口, 返回整个响应体"""
        cookies = [self.parser.cookiejar.cookies_str] if self.logged_in else []
        # 登录态失效时退回访客身份
        for cookie in [*cookies, None]:
            if cookie is None:
                cookie = await self._visitor_cookie()
            headers = {
                "User-Agent": self.parser.ios_headers["User-Agent"],
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": referer or self.HOME,
                "Cookie": cookie,
            }
            async with self.parser.session.get(
                self.HOME + path, params=params, headers=headers, allow_redirects=False
            ) as resp:
                if resp.status != 200 or "json" not in resp.content_type:
                    continue
                payload = await resp.json(content_type=None)
            if payload.get("ok") != -100:
                return payload
        raise ParseException(LOGIN_TIP)

    async def _visitor_cookie(self) -> str:
        async with self._lock:
            if self._visitor and time() < self._expires:
                return self._visitor
            # 换身份要跨几个域名带 Cookie, 用独立会话, 不污染解析器的会话
            async with ClientSession(
                timeout=ClientTimeout(total=15), proxy=self.parser.proxy
            ) as session:
                headers = {"User-Agent": self.parser.ios_headers["User-Agent"]}
                async with session.get(self.HOME, headers=headers) as resp:
                    page = await resp.text()
                ver = re.search(r"&ver=(\d+)", page)
                request_id = re.search(r'request_id\s*=\s*"(\w+)"', page)
                if not ver or not request_id:
                    raise ParseException("微博访客身份获取失败")
                async with session.post(
                    self.VISITOR,
                    headers=headers,
                    data={
                        "cb": "visitor_gray_callback",
                        "ver": ver[1],
                        "request_id": request_id[1],
                        "tid": "",
                        "from": "weibo",
                        "webdriver": "false",
                        "rid": str(int(time() * 1000)),
                        "return_url": self.HOME,
                    },
                ) as resp:
                    await resp.read()
                cookies = {c.key: c.value for c in session.cookie_jar}
            if "SUB" not in cookies:
                raise ParseException("微博访客身份获取失败")
            self._visitor = "; ".join(f"{k}={v}" for k, v in cookies.items())
            self._expires = time() + self.VISITOR_TTL
            return self._visitor
