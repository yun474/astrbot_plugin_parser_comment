"""大模型翻译: 语言判断、批量请求、失败兜底"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs


@pytest.fixture
def translate(monkeypatch):
    install_stubs(monkeypatch)
    monkeypatch.delitem(sys.modules, "core.translate", raising=False)
    return importlib.import_module("core.translate")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello world, nice to meet you", True),
        ("お父さんが帰ってくると嬉しい", True),
        ("고양이가 너무 귀여워요", True),
        ("今天用 ChatGPT Plus 写了个插件，太好用了", False),
        ("東京駅の近くで食べた", True),
        ("@someone https://t.co/abcdef #cat [doge]", False),
        ("哈哈哈", False),
        ("lol", False),
        ("🎉🎉 666", False),
    ],
)
def test_detects_foreign_text(translate, text, expected):
    assert translate.needs_translation(text, "简体中文") is expected


def test_other_targets(translate):
    assert translate.needs_translation("今天天气真好", "English")
    assert not translate.needs_translation("What a nice day", "English")
    assert translate.needs_translation("今天天气真好", "日本語")


def make(translate, reply):
    provider = SimpleNamespace(
        text_chat=AsyncMock(
            side_effect=reply if isinstance(reply, Exception) else None,
            return_value=SimpleNamespace(completion_text=reply),
        )
    )
    cfg = SimpleNamespace(
        translate_enable=True, translate_target="简体中文", translate_provider=""
    )
    translate.setup(cfg, SimpleNamespace(get_using_provider=lambda: provider))
    return provider


def test_batches_and_caches(translate):
    reply = '```json\n{"0": "你好世界", "1": "这只猫真可爱"}\n```'
    provider = make(translate, reply)
    texts = ["Hello world", "已经是中文了", None, "Such a cute cat", "Hello world"]
    expected = ["你好世界", None, None, "这只猫真可爱", "你好世界"]
    assert asyncio.run(translate.translate(texts)) == expected
    prompt = provider.text_chat.await_args.kwargs["prompt"]
    assert json.loads(prompt) == {"0": "Hello world", "1": "Such a cute cat"}

    assert asyncio.run(translate.translate(texts)) == expected
    assert provider.text_chat.await_count == 1


@pytest.mark.parametrize("reply", [RuntimeError("欠费"), "抱歉，我不能", ""])
def test_failure_keeps_original(translate, reply):
    make(translate, reply)
    assert asyncio.run(translate.translate(["Hello world"])) == [None]


def test_result_gets_translation(translate):
    make(translate, '{"0": "标题译文", "1": "正文译文"}')
    result = SimpleNamespace(title="Big title", text="Some body", repost=None)
    asyncio.run(translate.translate_result(result))
    assert result.title == "Big title\n标题译文"
    assert result.text == "Some body\n\n【译文】\n正文译文"

    translate.setup(SimpleNamespace(translate_enable=False), None)
    result = SimpleNamespace(title="Big title", text=None, repost=None)
    asyncio.run(translate.translate_result(result))
    assert result.title == "Big title"
