"""通用扫码登录: 打开平台官方登录页, 把页面上的二维码截图发出去, 登录成功后取回 Cookie

各平台只差登录页地址、二维码元素和登录后才有的 Cookie 名, 都写在 SITES 里。
B站有专门的接口, 不走这里。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from astrbot.api import logger

from .exception import ParseException


@dataclass(frozen=True, slots=True)
class LoginSite:
    url: str
    qr: str
    """二维码元素的选择器"""
    cookies: tuple[str, ...]
    """登录后才会出现 (或换新值) 的 Cookie, 任意一个即可"""
    domain: str
    """只保存这个域名下的 Cookie"""
    app: str
    """用哪个 App 扫"""
    click: str | None = None
    """二维码要先点哪个按钮才出现"""
    after: str | None = None
    """登录后再访问一次的页面, 用来同步其他子域名的登录态"""


SITES: dict[str, LoginSite] = {
    "douyin": LoginSite(
        url="https://www.douyin.com/jingxuan",
        qr='img[src^="data:image/png"]',
        cookies=("sessionid", "sessionid_ss"),
        domain="douyin.com",
        app="抖音",
    ),
    "kuaishou": LoginSite(
        url="https://passport.kuaishou.com/pc/account/login/?sid=kuaishou.server.web"
        "&callback=https%3A%2F%2Fwww.kuaishou.com%2F",
        qr='img[src^="data:image/png"]',
        cookies=("kuaishou.server.web_st", "kuaishou.server.webday7_st"),
        domain="kuaishou.com",
        app="快手",
        click="扫码登录",
    ),
    "xhs": LoginSite(
        url="https://www.xiaohongshu.com/login",
        qr="img.qrcode-img",
        cookies=("web_session",),
        domain="xiaohongshu.com",
        app="小红书",
    ),
    "weibo": LoginSite(
        url="https://passport.weibo.com/sso/signin?entry=miniblog&source=miniblog"
        "&url=https%3A%2F%2Fweibo.com%2F",
        qr='img[src*="qr.weibo.cn"]',
        cookies=("SUB",),
        domain="weibo.com",
        app="微博",
    ),
    "zhihu": LoginSite(
        url="https://www.zhihu.com/signin?next=%2F",
        qr="canvas",
        cookies=("z_c0",),
        domain="zhihu.com",
        app="知乎",
    ),
    "xiaoheihe": LoginSite(
        url="https://login.xiaoheihe.cn/",
        qr="canvas",
        cookies=("pkey", "user_pkey"),
        domain="xiaoheihe.cn",
        app="小黑盒",
        after="https://www.xiaoheihe.cn/",
    ),
    # 视频号解析借用腾讯元宝的接口, 要的是元宝的登录态
    "shipinhao": LoginSite(
        url="https://yuanbao.tencent.com/",
        qr="img.js_qrcode_img",
        cookies=("hy_token",),
        domain="yuanbao.tencent.com",
        app="微信",
    ),
    "nga": LoginSite(
        url="https://bbs.nga.cn/nuke.php?__lib=login&__act=account&login",
        qr='img[src^="data:image/png"]',
        cookies=("ngaPassportCid",),
        domain="nga.cn",
        app="NGA",
    ),
}

QR_TIMEOUT = 50
"""等二维码出现的秒数"""
SCAN_TIMEOUT = 170
"""等用户扫码确认的秒数, 官 Bot 的被动回复 5 分钟内有效"""
QR_MARGIN = 14
"""截图时二维码四周多留的白边, 太贴边手机识别不出来"""


class QrLogin:
    """一次扫码登录: async with 期间页面保持打开"""

    def __init__(self, parser):
        self.parser = parser
        self.site = SITES[parser.platform.name]
        self._manager = None
        self._context = None
        self._page = None
        self._qr = None
        self._before: dict[str, str] = {}

    async def __aenter__(self) -> QrLogin:
        options = {
            "locale": "zh-CN",
            "viewport": {"width": 1280, "height": 860},
            "device_scale_factor": 2,
        }
        if self.parser.proxy:
            options["proxy"] = {"server": self.parser.proxy}
        await self.parser.html_renderer.wait_ready()
        self._manager = self.parser.html_renderer.browser_context(**options)
        self._context = await self._manager.__aenter__()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._manager.__aexit__(*exc)

    async def qrcode(self) -> bytes:
        """打开登录页, 返回二维码 PNG"""
        self._page = await self._context.new_page()
        try:
            async with asyncio.timeout(QR_TIMEOUT):
                await self._page.goto(self.site.url, wait_until="commit")
                clicked = self.site.click is None
                while True:
                    if not clicked:
                        clicked = await self._click(self.site.click)
                    if box := await self._find_qr():
                        break
                    await asyncio.sleep(1)
                # 二维码刚插入时可能还没画完
                await asyncio.sleep(1)
                box = await self._find_qr() or box
                self._before = await self._login_cookies()
                return await self._page.screenshot(
                    clip={
                        "x": max(0, box["x"] - QR_MARGIN),
                        "y": max(0, box["y"] - QR_MARGIN),
                        "width": box["width"] + 2 * QR_MARGIN,
                        "height": box["height"] + 2 * QR_MARGIN,
                    }
                )
        except Exception as e:
            raise ParseException(
                f"{self.parser.platform.display_name}登录页没有给出二维码，"
                "可能触发了人机验证，请稍后再试或手动填写 Cookie"
            ) from e

    async def wait(self) -> str:
        """等待扫码确认, 返回可直接写进配置的 Cookie 串"""
        deadline = time.monotonic() + SCAN_TIMEOUT
        while time.monotonic() < deadline:
            await asyncio.sleep(2)
            current = await self._login_cookies()
            fresh = any(v and v != self._before.get(k) for k, v in current.items())
            # 有的平台给游客也发同名 Cookie, 二维码消失 (页面已跳转) 才算真的登录了
            if fresh and not await self._find_qr():
                break
        else:
            raise ParseException("二维码已过期，请重新发送扫码登录指令")
        await asyncio.sleep(3)  # 跳转过程中还会补发几个 Cookie
        if self.site.after:
            try:
                await self._page.goto(self.site.after, wait_until="load", timeout=15000)
            except Exception as e:  # noqa: BLE001 - 主登录态已经拿到
                logger.debug(f"[扫码登录] 同步登录态失败: {e}")
        return "; ".join(f"{k}={v}" for k, v in (await self._cookies()).items())

    async def _click(self, text: str) -> bool:
        try:
            await self._page.get_by_text(text, exact=True).first.click(timeout=2000)
        except Exception:  # noqa: BLE001 - 页面还没加载完
            return False
        return True

    async def _find_qr(self) -> dict | None:
        """二维码在页面上的位置; 登录框可能在 iframe 里"""
        for frame in self._page.frames:
            try:
                for element in await frame.query_selector_all(self.site.qr):
                    box = await element.bounding_box()
                    if (
                        box
                        and 110 <= box["width"] <= 400
                        and abs(box["width"] - box["height"]) <= 2
                    ):
                        return box
            except Exception:  # noqa: BLE001 - 跳转时 frame 会失效
                continue
        return None

    async def _cookies(self) -> dict[str, str]:
        found = {}
        domain = self.site.domain
        # 域名越具体越靠后, 同名时以具体的为准
        for cookie in sorted(
            await self._context.cookies(), key=lambda c: len(c["domain"])
        ):
            host = cookie["domain"].lstrip(".")
            if cookie["name"] and (host == domain or host.endswith(f".{domain}")):
                found[cookie["name"]] = cookie["value"]
        return found

    async def _login_cookies(self) -> dict[str, str]:
        cookies = await self._cookies()
        return {k: cookies[k] for k in self.site.cookies if k in cookies}
