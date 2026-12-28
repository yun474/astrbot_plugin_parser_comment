"""B站扫码登录、凭证容错"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
from types import SimpleNamespace

import pytest

pytest.importorskip("curl_cffi")
pytest.importorskip("qrcode")

from stubs import ROOT, install_stubs


class Credential:
    def __init__(self, valid=True, refresh=False):
        self.cookies, self.valid, self.refresh_result = {}, valid, refresh

    @staticmethod
    def from_cookies(cookies):
        credential = Credential()
        credential.cookies = dict(cookies)
        return credential

    def get_cookies(self):
        return self.cookies

    async def check_valid(self):
        if isinstance(self.valid, Exception):
            raise self.valid
        return self.valid

    async def check_refresh(self):
        if isinstance(self.refresh_result, Exception):
            raise self.refresh_result
        return self.refresh_result

    def has_ac_time_value(self):
        return True

    has_bili_jct = has_ac_time_value

    async def refresh(self):
        raise RuntimeError("刷新失败")


@pytest.fixture
def modules(monkeypatch):
    install_stubs(monkeypatch)
    api = types.ModuleType("bilibili_api")
    api.Credential = Credential
    package = types.ModuleType("core.parsers.bilibili")
    package.__path__ = [str(ROOT / "core" / "parsers" / "bilibili")]
    monkeypatch.setitem(sys.modules, "bilibili_api", api)
    monkeypatch.setitem(sys.modules, "core.parsers.bilibili", package)
    for name in ("qr_login", "login"):
        monkeypatch.delitem(
            sys.modules, f"core.parsers.bilibili.{name}", raising=False
        )
    qr = importlib.import_module("core.parsers.bilibili.qr_login")
    return qr, importlib.import_module("core.parsers.bilibili.login")


def make_login(module, tmp_path, cookies=""):
    bilibili = SimpleNamespace(cookies=cookies, use_proxy=False)
    return module.BilibiliLogin(
        SimpleNamespace(
            data_dir=tmp_path, proxy=None, parser=SimpleNamespace(bilibili=bilibili)
        )
    )


@pytest.mark.parametrize(
    ("url", "set_cookie"),
    [
        ("https://a.b/c?DedeUserID=1&SESSDATA=x%2Cy&bili_jct=z&Expires=9", {}),
        ("", {"SESSDATA": "x%2Cy", "bili_jct": "z", "DedeUserID": "1"}),
    ],
)
def test_login_cookies_from_url_or_set_cookie(modules, url, set_cookie):
    cookies = modules[0].extract_login_cookies(
        {"url": url, "refresh_token": "r"}, set_cookie
    )
    assert cookies == {
        "SESSDATA": "x%2Cy",
        "bili_jct": "z",
        "DedeUserID": "1",
        "ac_time_value": "r",
    }


def test_scan_survives_network_error_and_saves_credential(
    modules, tmp_path, monkeypatch
):
    qr, login_module = modules
    login = make_login(login_module, tmp_path)
    steps = iter(
        [
            RuntimeError("超时"),
            qr.QrResult(qr.QrState.WAITING),
            qr.QrResult(qr.QrState.SCANNED),
            qr.QrResult(qr.QrState.SCANNED),
            qr.QrResult(qr.QrState.DONE, {"SESSDATA": "s"}),
        ]
    )

    async def poll():
        step = next(steps)
        if isinstance(step, Exception):
            raise step
        return step

    async def no_sleep(_):
        return None

    login._qr_login.poll = poll
    monkeypatch.setattr(login_module.asyncio, "sleep", no_sleep)

    async def run():
        return [tip async for tip in login.check_qr_state()]

    assert asyncio.run(run()) == ["二维码已扫描, 请确认登录", "登录成功"]
    assert json.loads(login.credential_file.read_text())["SESSDATA"] == "s"


def test_cookie_string_with_trailing_semicolon(modules, tmp_path):
    login = make_login(modules[1], tmp_path)
    assert login._cookies_to_dict("SESSDATA=a=b; ;bili_jct=c;") == {
        "SESSDATA": "a=b",
        "bili_jct": "c",
    }


@pytest.mark.parametrize(
    "credential",
    [
        Credential(valid=RuntimeError("-101")),
        Credential(refresh=RuntimeError("-101")),
        Credential(refresh=True),
    ],
)
def test_check_errors_do_not_break_parsing(modules, tmp_path, credential):
    login = make_login(modules[1], tmp_path)
    login._credential = credential
    assert asyncio.run(login.credential) is credential


def test_unverified_cookie_does_not_overwrite_saved_credential(modules, tmp_path):
    login = make_login(modules[1], tmp_path, "SESSDATA=new")
    login.credential_file.parent.mkdir(parents=True)
    login.credential_file.write_text('{"SESSDATA": "good"}')

    async def broken(_):
        return None

    login._is_valid = broken
    assert asyncio.run(login.credential).cookies == {"SESSDATA": "new"}
    assert "good" in login.credential_file.read_text()
