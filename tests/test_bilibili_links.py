"""B站视频链接规则、图片动态"""

from __future__ import annotations

import importlib
import re
import sys
import types

import pytest

msgspec = pytest.importorskip("msgspec")

from stubs import ROOT, install_stubs


@pytest.fixture
def load(monkeypatch):
    install_stubs(monkeypatch)
    package = types.ModuleType("core.parsers.bilibili")
    package.__path__ = [str(ROOT / "core" / "parsers" / "bilibili")]
    monkeypatch.setitem(sys.modules, "core.parsers.bilibili", package)
    return lambda name: importlib.import_module(f"core.parsers.bilibili.{name}")


@pytest.mark.parametrize(
    ("url", "page"),
    [
        ("https://www.bilibili.com/video/BV1584y167sD", None),
        ("https://www.bilibili.com/video/BV1584y167sD?p=2", "2"),
        ("https://www.bilibili.com/video/BV1584y167sD/?p=2", "2"),
        ("https://www.bilibili.com/video/BV1584y167sD/?share_source=copy_web&p=2", "2"),
        ("https://www.bilibili.com/zh-Hans/video/BV1584y167sD?p=3", "3"),
        ("https://www.bilibili.com/video/BV1584y167sD?sp=2#comments&p=3", None),
        ("https://www.bilibili.com/video/BV1584y167sD?p=1234", None),
        (
            "https://www.bilibili.com/video/BV1584y167sD?from=share "
            "https://www.bilibili.com/video/BV1uukYzeEHo?p=2",
            None,
        ),
    ],
)
def test_video_link_page(load, url, page):
    # 解析器入口依赖 bilibili_api，这里从源码取出实际使用的规则
    common = load("common")
    source = (ROOT / "core/parsers/bilibili/__init__.py").read_text(encoding="utf-8")
    raw = re.search(r'"/BV",\s+rf"(.+)",', source).group(1)
    pattern = (
        raw.replace("{LANG_PREFIX}", common.LANG_PREFIX)
        .replace("{PAGE_QUERY}", common.PAGE_QUERY)
        .replace("{{10}}", "{10}")
    )
    matched = re.search(pattern, url)
    assert matched["bvid"] == "BV1584y167sD"
    assert matched["page_num"] == page


def _opus(load, modules):
    opus = load("opus")
    author = {"name": "up", "face": "", "mid": 1, "pub_time": "", "pub_ts": "1"}
    item = {
        "id_str": "1",
        "type": 1,
        "modules": [
            {"module_type": "MODULE_TYPE_AUTHOR", "module_author": author},
            *modules,
        ],
    }
    # 接口把 pub_ts 改成了字符串，解析器用宽松模式转换
    data = msgspec.convert({"item": item}, opus.OpusItem, strict=False)
    assert data.timestamp == 1
    return [node.url for node in data.gen_text_img() if hasattr(node, "url")]


TOP = {
    "module_type": "MODULE_TYPE_TOP",
    "module_top": {"display": {"album": {"pics": [{"url": "a"}, {"url": "b"}]}}},
}


def test_opus_uses_top_album_when_body_has_no_image(load):
    assert _opus(load, [TOP]) == ["a", "b"]


def test_opus_exposes_module_stat(load):
    opus = load("opus")
    stat = {"module_type": "MODULE_TYPE_STAT", "module_stat": {"like": {"count": 7}}}
    item = {"id_str": "1", "type": 1, "modules": [stat]}
    data = msgspec.convert({"item": item}, opus.OpusItem, strict=False)
    assert data.stat["like"]["count"] == 7 and data.stat["coin"] is None


def test_opus_does_not_repeat_body_images(load):
    body = {
        "module_type": "MODULE_TYPE_CONTENT",
        "module_content": {
            "paragraphs": [{"para_type": 2, "pic": {"pics": [{"url": "a"}], "style": 1}}]
        },
    }
    assert _opus(load, [TOP, body]) == ["a"]
