"""抖音纯作品 ID 规则: 只认整条消息就是作品 ID, 其他长数字不误触发"""

from __future__ import annotations

import importlib
import re

import pytest

pytest.importorskip("aiohttp")
pytest.importorskip("msgspec")
pytest.importorskip("yt_dlp")

from stubs import install_stubs


@pytest.fixture
def raw_id_pattern(monkeypatch: pytest.MonkeyPatch) -> re.Pattern[str]:
    install_stubs(monkeypatch)
    module = importlib.import_module("core.parsers.douyin")
    pattern = dict(module.DouyinParser._key_patterns)[""]
    return re.compile(pattern) if isinstance(pattern, str) else pattern


@pytest.mark.parametrize("text", ["7574300896016862490", " 7521023890996514083\n"])
def test_bare_video_id_matches(raw_id_pattern, text):
    searched = raw_id_pattern.search(text)
    assert searched is not None
    assert searched.group("vid") == text.strip()


@pytest.mark.parametrize(
    "text",
    [
        "订单号 202612101626331234",
        "恭喜发财 202612101234567890 大吉大利",
        "看看这个 7574300896016862490",
        "1866123456789012345",
        "1111111111111111111",
        "12345678901234567890",
        "757430089601686249",
    ],
)
def test_other_long_numbers_ignored(raw_id_pattern, text):
    assert raw_id_pattern.search(text) is None
