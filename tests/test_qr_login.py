"""通用扫码登录: 登录判定与 Cookie 整理"""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs


@pytest.fixture
def qr(monkeypatch):
    install_stubs(monkeypatch)
    module = importlib.import_module("core.qr_login")
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    return module


def cookie(name, value, domain=".xiaohongshu.com"):
    return {"name": name, "value": value, "domain": domain}


def make_login(qr, states):
    """states: 每次轮询时的 (Cookie 列表, 二维码是否还在)"""
    parser = SimpleNamespace(
        platform=SimpleNamespace(name="xhs", display_name="小红书"), proxy=None
    )
    login = qr.QrLogin(parser)
    current = {"i": 0}

    async def cookies():
        return states[min(current["i"], len(states) - 1)][0]

    async def find():
        visible = states[min(current["i"], len(states) - 1)][1]
        current["i"] += 1
        return {"x": 0} if visible else None

    login._context = SimpleNamespace(cookies=cookies)
    login._find_qr = find
    login._before = {"web_session": "guest"}
    return login, current


def test_waits_until_qr_is_gone_and_filters_domains(qr):
    guest = [cookie("web_session", "guest2")]
    done = [
        cookie("web_session", "real"),
        cookie("a1", "x", "www.xiaohongshu.com"),
        cookie("other", "x", "notxiaohongshu.com"),
    ]
    # 游客 Cookie 换了值但二维码还在, 不能算登录成功
    login, current = make_login(qr, [(guest, True), (guest, True), (done, False)])
    assert asyncio.run(login.wait()) == "web_session=real; a1=x"
    assert current["i"] == 3


def test_timeout_reports_expired(qr, monkeypatch):
    login, _ = make_login(qr, [([cookie("web_session", "guest")], True)])
    clock = iter(range(0, 10_000, 60))
    monkeypatch.setattr(qr.time, "monotonic", lambda: next(clock))
    with pytest.raises(qr.ParseException, match="过期"):
        asyncio.run(login.wait())


def test_sites_match_parsers(qr):
    search = importlib.import_module("core.search")
    assert set(qr.SITES) <= set(search.ALIASES.values())
