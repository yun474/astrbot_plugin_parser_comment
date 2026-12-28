"""B站网页端扫码登录

bilibili-api 只会从轮询结果的 url 参数里取登录 Cookie，B站改为通过 Set-Cookie
下发后会取不到。这里自行请求接口，两种下发方式都识别。
"""

import asyncio
import html
import io
from dataclasses import dataclass, field
from enum import Enum

import qrcode
from curl_cffi.requests import AsyncSession

GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
LOGIN_COOKIE_NAMES = ("SESSDATA", "bili_jct", "DedeUserID")


class QrState(Enum):
    WAITING = 86101
    SCANNED = 86090
    EXPIRED = 86038
    DONE = 0


@dataclass(slots=True)
class QrResult:
    state: QrState
    cookies: dict[str, str] = field(default_factory=dict)


def extract_login_cookies(
    data: dict, response_cookies: dict[str, str]
) -> dict[str, str]:
    """合并 url 参数和 Set-Cookie 里的登录信息，保留 SESSDATA 原有的百分号编码"""
    query = html.unescape(data.get("url") or "").partition("?")[2]
    from_url = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
    cookies = {
        name: value
        for name in LOGIN_COOKIE_NAMES
        if (value := response_cookies.get(name) or from_url.get(name))
    }
    if refresh_token := data.get("refresh_token"):
        cookies["ac_time_value"] = refresh_token
    return cookies


class BiliQrLogin:
    def __init__(self, proxy: str | None = None):
        self.proxy = proxy
        self._key = ""

    async def _get(self, url: str, **params: str) -> tuple[dict, dict[str, str]]:
        async with AsyncSession(impersonate="chrome131") as session:
            resp = await session.get(
                url,
                params=params,
                headers={"Referer": "https://www.bilibili.com/"},
                proxy=self.proxy,
                timeout=10,
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") != 0:
                raise RuntimeError(f"B站扫码接口返回错误: {payload.get('message')}")
            cookies = {c.name: c.value or "" for c in resp.cookies.jar}
            return payload["data"], cookies

    async def generate(self) -> bytes:
        """申请二维码，返回 PNG 图片"""
        data, _ = await self._get(GENERATE_URL)
        self._key = data["qrcode_key"]
        return await asyncio.to_thread(self._render, data["url"])

    @staticmethod
    def _render(content: str) -> bytes:
        buffer = io.BytesIO()
        qrcode.make(content).save(buffer, format="PNG")
        return buffer.getvalue()

    async def poll(self) -> QrResult:
        data, response_cookies = await self._get(POLL_URL, qrcode_key=self._key)
        state = QrState(data["code"])
        if state is not QrState.DONE:
            return QrResult(state)
        return QrResult(state, extract_login_cookies(data, response_cookies))
