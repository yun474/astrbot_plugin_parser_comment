from __future__ import annotations

import importlib.util
from pathlib import Path

# 直接按文件加载，避免导入 bilibili 包时拉起 bilibili_api 等重依赖
_PATH = Path(__file__).resolve().parents[1] / "core" / "parsers" / "bilibili" / "mirror.py"
_spec = importlib.util.spec_from_file_location("bili_mirror", _PATH)
assert _spec and _spec.loader
mirror = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mirror)

COSOV = "https://upos-sz-mirrorcosov.bilivideo.com/a.m4s?x=1"
ALI = "https://upos-sz-mirrorali.bilivideo.com/a.m4s?x=1"
COS = "https://upos-sz-mirrorcos.bilivideo.com/a.m4s?x=1"


def test_cosov_moved_to_last_and_order_kept():
    assert mirror.order_stream_urls(COSOV, [ALI, COS]) == [ALI, COS, COSOV]
    assert mirror.order_stream_urls(ALI, [COSOV, COS]) == [ALI, COS, COSOV]


def test_dedup_and_empty_values():
    assert mirror.order_stream_urls(ALI, [ALI, "", None, COS]) == [ALI, COS]
    assert mirror.order_stream_urls(COSOV, None) == [COSOV]
    assert mirror.order_stream_urls(None, None) == []


def test_stream_urls_from_raw_item():
    assert mirror.stream_urls_from_item(
        {"baseUrl": COSOV, "backupUrl": [ALI]}
    ) == [ALI, COSOV]
    assert mirror.stream_urls_from_item(
        {"base_url": COSOV, "backup_url": [COS]}
    ) == [COS, COSOV]
    assert mirror.stream_urls_from_item({"url": ALI, "backup_url": None}) == [ALI]
    assert mirror.stream_urls_from_item({}) == []


def test_stream_headers_adds_full_range_without_mutating():
    headers = {"Referer": "https://www.bilibili.com/"}
    assert mirror.stream_headers(headers) == {
        "Referer": "https://www.bilibili.com/",
        "Range": "bytes=0-",
    }
    assert "Range" not in headers
