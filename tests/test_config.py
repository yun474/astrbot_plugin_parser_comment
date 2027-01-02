"""配置分组, 以及旧版平铺配置的迁移"""

from __future__ import annotations

import copy
import importlib
import json
import sys
import types
from types import SimpleNamespace

import pytest
from stubs import ROOT, install_stubs

SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text("utf-8-sig"))
TEMPLATES = SCHEMA["parsers_template"]["templates"]
DEFAULT_ITEMS = json.loads((ROOT / "default_template.json").read_text("utf-8-sig"))


def defaults(items: dict) -> dict:
    return {
        key: defaults(meta["items"]) if meta["type"] == "object" else meta["default"]
        for key, meta in items.items()
        if "default" in meta or meta["type"] == "object"
    }


class FakeAstrBotConfig(dict):
    """和 AstrBot 一样按 schema 补默认值、丢弃未知顶层键"""

    def __init__(self, stored: dict):
        base = {**defaults(SCHEMA), "parsers_template": []}
        for key, value in copy.deepcopy(stored).items():
            if key in base:
                base[key] = value
        super().__init__(base)
        self.saved = 0

    def save_config(self):
        self.saved += 1


@pytest.fixture
def config(monkeypatch, tmp_path):
    install_stubs(monkeypatch)

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    module("astrbot.core.config.astrbot_config", AstrBotConfig=FakeAstrBotConfig)
    module("astrbot.core.star.context", Context=object)
    module(
        "astrbot.core.star.star_tools",
        StarTools=SimpleNamespace(get_data_dir=lambda _: tmp_path),
    )
    module(
        "astrbot.core.utils.astrbot_path",
        get_astrbot_plugin_path=lambda: str(tmp_path / "plugins"),
    )
    monkeypatch.delitem(sys.modules, "core.config")
    loaded = importlib.import_module("core.config")
    context = SimpleNamespace(get_config=dict)
    return lambda stored: loaded.PluginConfig(stored, context)


OLD = {
    "proxy": "http://127.0.0.1:7890",
    "whitelist": ["a"],
    "blacklist": ["b"],
    "forward_threshold": 5,
    "source_max_size": 50,
    "arbiter": True,
    "parsers_template": [
        {
            "__template_key": "bilibili",
            "enable": True,
            "cookies": "SESSDATA=1",
            "comment_render_enable": False,
            "comment_limit": 3,
            "live_photo_enable": False,
        },
        {"__template_key": "youtube", "enable": False, "use_proxy": True},
    ],
}


def test_old_config_keeps_every_value(config):
    raw = FakeAstrBotConfig(OLD)
    cfg = config(raw)
    assert cfg.proxy == "http://127.0.0.1:7890"
    assert (cfg.whitelist, cfg.blacklist) == (["a"], ["b"])
    assert (cfg.forward_threshold, cfg.max_size) == (5, 50 << 20)
    bili = cfg.parser.bilibili
    assert (bili.enable, bili.cookies) == (True, "SESSDATA=1")
    assert (bili.comment_render_enable, bili.comment_limit) == (False, 3)
    assert bili.live_photo_enable is False
    assert bili.comment_show_replies is None  # 旧版没有的键仍按未填写处理
    assert cfg.parser.enabled_platforms() == ["bilibili"]
    assert raw["network"]["proxy"] == "http://127.0.0.1:7890"
    assert raw["parsers_template"][0]["comment"]["comment_limit"] == 3
    assert "comment_limit" not in raw["parsers_template"][0]
    assert raw.saved


def test_migration_runs_once_and_writes_reach_groups(config):
    raw = FakeAstrBotConfig(OLD)
    config(raw)
    raw["network"]["proxy"] = ""  # 用户在新页面里清空了代理
    raw.saved = 0
    cfg = config(FakeAstrBotConfig(raw))
    assert cfg.proxy is None  # 不会被旧值盖回去
    cfg.add_blacklist("c")
    cfg.parser.bilibili.cookies = "new"
    assert cfg.raw_data()["session"]["blacklist"] == ["b", "c"]
    assert cfg.raw_data()["parsers_template"][0]["cookies"] == "new"
    cfg.remove_blacklist("c")
    assert cfg.blacklist == ["b"]


@pytest.mark.parametrize(("stored", "expected"), [(4, 2), (6, 6), (0, 0)])
def test_merge_threshold_follows_new_default(config, stored, expected):
    raw = FakeAstrBotConfig(OLD)
    config(raw)
    raw["config_version"] = 1
    raw["mode"]["image_merge_threshold"] = stored
    raw.saved = 0
    assert config(raw).image_merge_threshold == expected
    assert raw.saved
    # 升级只做一次, 之后手动改回 4 不会再被动
    raw["mode"]["image_merge_threshold"] = 4
    assert config(raw).image_merge_threshold == 4


@pytest.mark.parametrize("enabled", [True, False])
def test_global_translate_switch_moves_into_foreign_platforms(config, enabled):
    raw = FakeAstrBotConfig(OLD)
    config(raw)
    raw["config_version"] = 2
    raw["search_translate"]["translate_enable"] = enabled
    cfg = config(raw)
    assert bool(cfg.parser.youtube.translate_model) is enabled
    assert not cfg.parser.youtube.translate_platform
    assert not cfg.parser.bilibili.translate_model
    # 之后手动关掉不会再被旧开关打开
    cfg.parser.youtube.translate_model = False
    assert config(raw).parser.youtube.translate_model is False


def test_translate_platforms_match_schema(config):
    platforms = sys.modules["core.config"].PluginConfig._TRANSLATE_PLATFORMS
    groups = {k: t["items"].get("translate") for k, t in TEMPLATES.items()}
    assert {k for k, v in groups.items() if v} == set(platforms)
    native = {k for k, v in groups.items() if v and "translate_platform" in v["items"]}
    assert native == {"twitter", "youtube"}


def test_schema_matches_config_class(config):
    config(FakeAstrBotConfig(OLD))
    module = sys.modules["core.config"]
    for group, keys in module.PluginConfig._GROUPS.items():
        assert tuple(SCHEMA[group]["items"]) == keys
        for key in keys:  # 隐藏的旧键要和原来的默认值一致, 否则新装时会带偏
            if key in SCHEMA:
                assert SCHEMA[key]["invisible"]
                assert SCHEMA[key]["default"] == SCHEMA[group]["items"][key]["default"]
    fields = module.ParserItem._fields()
    for name, template in TEMPLATES.items():
        for key, meta in template["items"].items():
            children = meta.get("items", {}) if meta["type"] == "object" else {}
            assert children or key in fields, (name, key)
            assert set(children) <= set(module.ParserItem._GROUPS.get(key, ()))


def test_default_platforms_follow_schema():
    for item in DEFAULT_ITEMS:
        key = item["__template_key"]
        assert item == {"__template_key": key, **defaults(TEMPLATES[key]["items"])}
