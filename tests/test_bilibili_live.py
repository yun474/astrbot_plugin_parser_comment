"""B站直播间: 链接匹配和直播信息文案"""

from __future__ import annotations

import importlib
import re
import sys
import types
from pathlib import Path
from zoneinfo import ZoneInfo

import msgspec
import pytest
from stubs import install_stubs

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch):
    install_stubs(monkeypatch)
    bilibili_pkg = types.ModuleType("core.parsers.bilibili")
    bilibili_pkg.__path__ = [str(ROOT / "core" / "parsers" / "bilibili")]
    monkeypatch.setitem(sys.modules, "core.parsers.bilibili", bilibili_pkg)
    for name in ("core.parsers.bilibili.common", "core.parsers.bilibili.live"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return importlib.import_module("core.parsers.bilibili.live")


def room_payload(**room_info) -> dict:
    return {
        "room_info": {
            "title": "赛事直播",
            "cover": "https://i0.hdslb.com/cover.jpg",
            "keyframe": "",
            "tags": "LPL,英雄联盟",
            "area_name": "游戏赛事",
            "parent_area_name": "赛事",
            **room_info,
        },
        "anchor_info": {
            "base_info": {"uname": "主播", "face": "", "gender": "保密"},
            "live_info": {"level": 1, "level_color": 0, "score": 0},
            "relation_info": {"attention": 18128757},
        },
        "watched_show": {"text_large": "4.6万人气"},
    }


def test_live_detail_shows_status_popularity_and_fans(live):
    data = msgspec.convert(
        room_payload(live_status=1, live_start_time=1794623151), live.RoomData
    )
    assert data.detail(TZ).splitlines() == [
        "🔴 直播中 · 4.6万人气",
        "开播时间: 2026-11-14 10:25",
        "分区: 游戏赛事 | 赛事",
        "标签: LPL,英雄联盟",
        "主播粉丝: 1812.9万",
    ]


def test_offline_room_marks_not_live(live):
    payload = room_payload(live_status=0, live_start_time=0, tags="")
    payload["watched_show"] = {"text_large": "363人看过"}
    data = msgspec.convert(payload, live.RoomData)
    assert data.detail(TZ).splitlines() == [
        "⚪ 未开播 · 363人看过",
        "分区: 游戏赛事 | 赛事",
        "主播粉丝: 1812.9万",
    ]


def test_old_payload_without_new_fields_still_converts(live):
    payload = room_payload()
    del payload["watched_show"]
    del payload["anchor_info"]["relation_info"]
    data = msgspec.convert(payload, live.RoomData)
    assert data.detail(TZ).splitlines()[0] == "⚪ 未开播"


@pytest.mark.parametrize(
    "url",
    [
        "https://live.bilibili.com/7734200?broadcast_type=0",
        "https://live.bilibili.com/h5/7734200",
        "https://live.bilibili.com/blanc/7734200",
    ],
)
def test_live_link_forms(url):
    source = (ROOT / "core" / "parsers" / "bilibili" / "__init__.py").read_text(
        encoding="utf-8"
    )
    pattern = re.search(r'@handle\("live\.bili", r"(.+?)"\)', source).group(1)
    assert re.search(pattern, url).group("room_id") == "7734200"
