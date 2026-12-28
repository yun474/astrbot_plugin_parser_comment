"""防抖：解析失败后可以马上重试"""

from __future__ import annotations

import ast
import asyncio
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import ROOT, install_stubs


@pytest.fixture
def modules(monkeypatch):
    install_stubs(monkeypatch)
    monkeypatch.delitem(sys.modules, "core.debounce", raising=False)
    return tuple(
        importlib.import_module(f"core.{name}")
        for name in ("debounce", "data", "exception")
    )


def test_record_is_kept_while_running_and_released_on_failure(modules):
    debouncer = modules[0].Debouncer(SimpleNamespace(debounce_interval=300))
    assert not debouncer.hit_link("s", "u")
    with pytest.raises(ValueError):
        with debouncer.attempt("s", "u") as attempt:
            assert debouncer.hit_link("s", "u")
            assert not debouncer.hit_resource("s", "r")
            attempt.resource_id = "r"
            raise ValueError
    assert not debouncer.hit_link("s", "u")
    assert not debouncer.hit_resource("s", "r")


def test_record_is_kept_after_success(modules):
    debouncer = modules[0].Debouncer(SimpleNamespace(debounce_interval=300))
    debouncer.hit_link("s", "u")
    with debouncer.attempt("s", "u") as attempt:
        attempt.succeeded = True
    assert debouncer.hit_link("s", "u")


def test_failed_media_allows_retry_but_limits_do_not(modules):
    _, data, exception = modules

    async def fail(exc):
        raise exc

    async def check(exc):
        task = asyncio.create_task(fail(exc))
        await asyncio.wait([task])
        result = data.ParseResult(
            platform=data.Platform("x", "x"), contents=[data.VideoContent(task)]
        )
        return result.has_failed_media()

    assert asyncio.run(check(exception.DownloadException("HTTP 403")))
    assert not asyncio.run(check(exception.SizeLimitException()))


def test_message_entry_marks_success_only_when_sent(modules):
    """入口方法：解析报错或发送失败时撤销记录，正常发出才保留"""
    debounce, data, exception = modules
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    method = next(n for n in cls.body if getattr(n, "name", "") == "_parse_and_send")
    future = ast.parse("from __future__ import annotations").body
    logger = SimpleNamespace(error=lambda *_: None, warning=lambda *_: None)
    namespace = {"ParseException": exception.ParseException, "logger": logger}
    exec(  # noqa: S102 - 仅执行仓库内的单个方法，避免加载 AstrBot 运行时
        compile(ast.Module(body=[*future, method], type_ignores=[]), "main.py", "exec"),
        namespace,
    )
    platform = data.Platform("x", "x")
    parser = SimpleNamespace(platform=platform, parse=AsyncMock())
    owner = SimpleNamespace(
        parser_map={"k": parser},
        cfg=SimpleNamespace(show_download_fail_tip=False),
        debouncer=debounce.Debouncer(SimpleNamespace(debounce_interval=300)),
        send_result=AsyncMock(),
    )
    event = SimpleNamespace(unified_msg_origin="s")
    searched = SimpleNamespace(group=lambda _: "u")

    async def run():
        assert not owner.debouncer.hit_link("s", "u")
        with owner.debouncer.attempt("s", "u") as attempt:
            await namespace["_parse_and_send"](
                owner, event, "k", searched, attempt, direct_media=False
            )

    parser.parse.side_effect = exception.ParseException("网络错误")
    asyncio.run(run())
    parser.parse.side_effect = None
    parser.parse.return_value = data.ParseResult(platform=platform, url="u")
    owner.send_result.return_value = False
    asyncio.run(run())
    owner.send_result.return_value = True
    asyncio.run(run())
    assert owner.debouncer.hit_link("s", "u")
