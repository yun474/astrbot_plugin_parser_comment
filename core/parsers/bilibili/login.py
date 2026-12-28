import asyncio
import json
from collections.abc import AsyncGenerator

from astrbot.api import logger
from bilibili_api import Credential

from ...config import PluginConfig
from .qr_login import BiliQrLogin, QrState


class BilibiliLogin:
    """哔哩哔哩登录类"""

    def __init__(self, config: PluginConfig):
        self.credential_file = config.data_dir / "cookies" / "bilibili_credential.json"
        self.raw_cookies = config.parser.bilibili.cookies
        self._credential: Credential | None = None
        self._qr_login = BiliQrLogin(
            config.proxy if config.parser.bilibili.use_proxy else None
        )

    def _save_credential(self):
        """存储哔哩哔哩登录凭证"""
        if self._credential is None:
            return

        self.credential_file.parent.mkdir(parents=True, exist_ok=True)
        self.credential_file.write_text(
            json.dumps(self._credential.get_cookies(), ensure_ascii=False)
        )

    def _load_credential(self):
        """从文件加载哔哩哔哩登录凭证"""
        if not self.credential_file.exists():
            return

        self._credential = Credential.from_cookies(
            json.loads(self.credential_file.read_text())
        )

    async def login_with_qrcode(self) -> bytes:
        """通过二维码登录获取哔哩哔哩登录凭证"""
        return await self._qr_login.generate()

    async def check_qr_state(self) -> AsyncGenerator[str, None]:
        """检查二维码登录状态"""
        scan_tip_pending = True

        for _ in range(30):
            try:
                result = await self._qr_login.poll()
            except Exception as e:
                # 偶发网络错误不影响二维码，下一轮继续查
                logger.warning(f"查询B站扫码状态失败, 稍后重试: {e!r}")
                await asyncio.sleep(2)
                continue
            match result.state:
                case QrState.DONE:
                    if not result.cookies.get("SESSDATA"):
                        logger.error("B站扫码成功, 但返回结果里没有 SESSDATA")
                        yield "登录失败: 没有拿到登录凭证, 请重新扫码"
                        break
                    self._credential = Credential.from_cookies(result.cookies)
                    self._save_credential()
                    yield "登录成功"
                    break
                case QrState.SCANNED:
                    if scan_tip_pending:
                        yield "二维码已扫描, 请确认登录"
                        scan_tip_pending = False
                case QrState.EXPIRED:
                    yield "二维码过期, 请重新生成"
                    break
            await asyncio.sleep(2)
        else:
            yield "二维码登录超时, 请重新生成"

    def _cookies_to_dict(self, cookies_str: str) -> dict[str, str]:
        """将 cookies 字符串转换为字典"""
        res = {}
        for cookie in cookies_str.split(";"):
            name, sep, value = cookie.strip().partition("=")
            if sep:
                res[name] = value
        return res

    async def _init_credential(self):
        """初始化哔哩哔哩登录凭证"""
        if not self.raw_cookies:
            self._load_credential()
            return

        credential = Credential.from_cookies(self._cookies_to_dict(self.raw_cookies))
        valid = await self._is_valid(credential)
        if valid is None:
            # 没验证过的凭证只在内存里用，不覆盖已保存的凭证文件
            self._credential = credential
        elif valid:
            logger.info(f"`parser_bili_ck` 有效, 保存到 {self.credential_file}")
            self._credential = credential
            self._save_credential()
        else:
            logger.info(f"`parser_bili_ck` 已过期, 尝试从 {self.credential_file} 加载")
            self._load_credential()

    @staticmethod
    async def _is_valid(credential: Credential) -> bool | None:
        """检查凭证是否有效；检查接口本身出错时返回 None，此时说明不了凭证失效"""
        try:
            return await credential.check_valid()
        except Exception as e:
            logger.warning(f"检查哔哩哔哩凭证失败, 继续使用当前凭证: {e!r}")
            return None

    async def _refresh_if_needed(self, credential: Credential) -> None:
        """刷新失败时沿用旧凭证，不中断解析"""
        try:
            if not await credential.check_refresh():
                return
            logger.info("哔哩哔哩凭证需要刷新")
            if not (credential.has_ac_time_value() and credential.has_bili_jct()):
                logger.warning(
                    "哔哩哔哩凭证刷新需要包含 `SESSDATA`, `ac_time_value` 项"
                )
                return
            await credential.refresh()
        except Exception as e:
            logger.warning(f"刷新哔哩哔哩凭证失败, 继续使用当前凭证: {e!r}")
            return
        logger.info(f"哔哩哔哩凭证刷新成功, 保存到 {self.credential_file}")
        self._save_credential()

    @property
    async def credential(self) -> Credential | None:
        """哔哩哔哩登录凭证"""

        if self._credential is None:
            await self._init_credential()
        if self._credential is None:
            return None

        if await self._is_valid(self._credential) is False:
            logger.warning("哔哩哔哩凭证已过期, 请重新配置")
            return None

        await self._refresh_if_needed(self._credential)
        return self._credential
