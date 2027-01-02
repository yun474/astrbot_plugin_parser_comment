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


MODEL = SimpleNamespace(translate_platform=None, translate_model=True)


def make(translate, reply):
    provider = SimpleNamespace(
        text_chat=AsyncMock(
            side_effect=reply if isinstance(reply, Exception) else None,
            return_value=SimpleNamespace(completion_text=reply),
        )
    )
    cfg = SimpleNamespace(translate_target="简体中文", translate_provider="")
    translate.setup(cfg, SimpleNamespace(get_using_provider=lambda: provider))
    return provider


def test_batches_and_caches(translate):
    reply = '```json\n{"0": "你好世界", "1": "这只猫真可爱"}\n```'
    provider = make(translate, reply)
    texts = ["Hello world", "已经是中文了", None, "Such a cute cat", "Hello world"]
    expected = ["你好世界", None, None, "这只猫真可爱", "你好世界"]
    assert asyncio.run(translate.translate(texts, MODEL)) == expected
    prompt = provider.text_chat.await_args.kwargs["prompt"]
    assert json.loads(prompt) == {"0": "Hello world", "1": "Such a cute cat"}

    assert asyncio.run(translate.translate(texts, MODEL)) == expected
    assert provider.text_chat.await_count == 1


@pytest.mark.parametrize("reply", [RuntimeError("欠费"), "抱歉，我不能", ""])
def test_failure_keeps_original(translate, reply):
    make(translate, reply)
    assert asyncio.run(translate.translate(["Hello world"], MODEL)) == [None]


def test_result_gets_translation(translate):
    make(translate, '{"0": "标题译文", "1": "正文译文"}')
    result = SimpleNamespace(
        title="Big title", text="Some body", repost=None, native_translate=None
    )
    asyncio.run(translate.translate_result(result, MODEL))
    assert result.title == "Big title\n标题译文"
    assert result.text == "Some body\n\n【译文】\n正文译文"

    off = SimpleNamespace(translate_platform=False, translate_model=False)
    result = SimpleNamespace(
        title="Big title", text=None, repost=None, native_translate=None
    )
    asyncio.run(translate.translate_result(result, off))
    assert result.title == "Big title"


@pytest.mark.parametrize(
    ("platform", "model", "expected", "asked"),
    [
        (True, False, ["平台译文", None, None], None),
        (False, True, ["模型甲", "模型乙", None], ["Hello world", "Second line"]),
        (True, True, ["平台译文", "模型乙", None], ["Second line"]),
        (False, False, [None, None, None], None),
    ],
)
def test_platform_first_then_model(translate, platform, model, expected, asked):
    """平台没翻出来 (报错或没有译文) 的才交给模型"""
    reply = {"Hello world": "模型甲", "Second line": "模型乙"}
    provider = make(
        translate,
        json.dumps({str(i): reply[t] for i, t in enumerate(asked or [])}),
    )
    called = []

    async def native(index, target):
        called.append((index, target))
        if index:
            raise RuntimeError("接口出错")
        return "平台译文"

    item = SimpleNamespace(translate_platform=platform, translate_model=model)
    texts = ["Hello world", "Second line", "已经是中文了"]
    assert asyncio.run(translate.translate(texts, item, native)) == expected
    assert called == ([(0, "简体中文"), (1, "简体中文")] if platform else [])
    if asked is None:
        provider.text_chat.assert_not_awaited()
    else:
        prompt = provider.text_chat.await_args.kwargs["prompt"]
        assert list(json.loads(prompt).values()) == asked


def test_slow_platform_keeps_finished_translations(translate, monkeypatch):
    make(translate, "")
    monkeypatch.setattr(translate, "NATIVE_TIMEOUT", 0.05)

    async def native(index, _):
        if index:
            await asyncio.sleep(5)
        return "译文"

    item = SimpleNamespace(translate_platform=True, translate_model=False)
    texts = ["Hello world", "Second line"]
    assert asyncio.run(translate.translate(texts, item, native)) == ["译文", None]


def test_native_requests(monkeypatch):
    install_stubs(monkeypatch)
    native = importlib.import_module("core.parsers.native_translate")
    replies, calls = [], []

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def raise_for_status(self):
            return None

        async def json(self, **_):
            return replies.pop(0)

    def request(url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    parser = SimpleNamespace(
        session=SimpleNamespace(get=request, post=request), headers={}
    )

    replies.append({"status": {"translation": {"text": "你好"}}})
    assert asyncio.run(native.tweet(parser, "20", "繁體中文")) == "你好"
    assert calls[-1][0].endswith("/20") and calls[-1][1]["params"] == {"lang": "zh-tw"}

    replies.append({"payload": {"translatedContent": {"content": "你好"}}})
    comment = {"id": "Ugx", "message": "Hello"}
    assert asyncio.run(native.youtube_comment(parser, comment, "简体中文")) == "你好"
    # 和网页提交的参数一致, 已用真实接口核对过
    assert calls[-1][1]["json"]["actions"] == [
        "CBYaA1VneCoBILoBASD6ARcaCQoHCgVIZWxsbxIDVWd4IgV6aC1DTg%3D%3D"
    ]

    replies.append(
        {
            "videoPrimaryInfoRenderer": {"title": {"runs": [{"text": "主题演讲"}]}},
            "attributedDescription": {"content": "Still in English, sorry"},
        }
    )

    async def video():
        load = native.youtube_video(parser, "vid")
        return [await load(i, "简体中文") for i in (0, 1)]

    # 没有中文版的简介仍是原文, 不能当成译文
    assert asyncio.run(video()) == ["主题演讲", None]
    assert not replies
