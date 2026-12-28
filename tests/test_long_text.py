"""长文文件与供其他插件调用的接口"""

from __future__ import annotations

import asyncio
import importlib
import re
import sys
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs


@pytest.fixture
def m(monkeypatch):
    install_stubs(monkeypatch)
    for name in list(sys.modules):
        if name.startswith("core.search") or name in ("core.api", "core.long_text"):
            monkeypatch.delitem(sys.modules, name)
    return SimpleNamespace(
        data=importlib.import_module("core.data"),
        exc=importlib.import_module("core.exception"),
        long=importlib.import_module("core.long_text"),
        api=importlib.import_module("core.api"),
    )


def make_cfg(tmp_path, threshold=1000):
    return SimpleNamespace(
        long_text_threshold=threshold, cache_dir=tmp_path, timezone=timezone.utc
    )


def make_result(m, **kwargs):
    return m.data.ParseResult(platform=m.data.Platform("weibo", "微博"), **kwargs)


def test_plain_long_text_becomes_file(m, tmp_path):
    text = "很长的正文" * 300
    result = make_result(m, title='带/非法:字符"的标题', text=text, timestamp=86400)
    m.long.attach_long_text(make_cfg(tmp_path), result)

    path = result.extra_groups[0].contents[0].path_task
    assert path.suffix == ".md" and path.name.startswith("带 非法 字符 的标题_")
    page = path.read_text(encoding="utf-8")
    assert text in page and "- 发布：1970-01-02 00:00" in page
    assert len(result.text) < 450 and result.text.endswith("（全文约 1500 字，见附件）")


@pytest.mark.parametrize("threshold", [0, 2000])
def test_short_or_disabled_keeps_result(m, tmp_path, threshold):
    result = make_result(m, text="正文" * 500)
    m.long.attach_long_text(make_cfg(tmp_path, threshold), result)
    assert result.text == "正文" * 500
    assert not result.extra_groups and not list(tmp_path.iterdir())


def test_mixed_article_keeps_images(m, tmp_path):
    d = m.data
    first, tail = "甲" * 700, "丙" * 50
    contents = [
        d.TextContent("标题行"),
        d.GraphicsContent(Path("1.jpg"), first, "图注"),
        d.TextContent("乙" * 600),
        d.ImageContent(Path("2.jpg")),
    ]
    groups = [d.SendGroup(contents[:2]), d.SendGroup(contents[2:])]
    result = make_result(m, text=tail, contents=contents, send_groups=groups)
    m.long.attach_long_text(make_cfg(tmp_path), result)

    page = result.extra_groups[0].contents[0].path_task.read_text(encoding="utf-8")
    order = [first, "*［图 1：图注］*", "乙" * 600, "*［图 2］*", tail]
    positions = [page.index(part) for part in order]
    assert positions == sorted(positions)

    sent = [c for g in result.send_groups for c in g.contents]
    assert [type(c).__name__ for c in sent] == [
        *("TextContent", "TextContent", "ImageContent", "ImageContent")
    ]
    assert sum(len(c.text) for c in sent if isinstance(c, d.TextContent)) < 450
    assert result.contents == sent


def test_api_returns_plain_data(m):
    d = m.data

    async def fail():
        raise m.exc.DownloadException("媒体下载失败")

    async def run():
        failed = asyncio.create_task(fail())
        result = make_result(
            m,
            title="标题",
            author=d.Author("作者"),
            contents=[
                d.VideoContent(Path("v.mp4"), duration=3),
                d.ImageContent(failed),
            ],
            extra_groups=[d.SendGroup([d.ImageContent(Path("c.jpg"))])],
        )
        parser = SimpleNamespace(
            platform=d.Platform("weibo", "微博"), parse=AsyncMock(return_value=result)
        )
        plugin = SimpleNamespace(
            parser_map={"weibo.com": parser, "weibo.cn": parser},
            _match_link=lambda text: (
                ("weibo.cn", re.match(".+", text)) if "weibo" in text else None
            ),
        )
        api = m.api.ParserApi(plugin)
        assert await api.list_platforms() == [
            {"name": "weibo", "display_name": "微博", "searchable": True}
        ]
        parsed = await api.parse("weibo.cn/1")
        assert parsed["media"] == [
            {"type": "video", "duration": 3, "path": "v.mp4"},
            {"type": "image", "error": "媒体下载失败"},
        ]
        assert parsed["extras"] == [{"type": "image", "path": "c.jpg"}]
        assert (parsed["platform"], parsed["author"]) == ("weibo", "作者")
        with pytest.raises(m.exc.ParseException):
            await api.parse("没有链接")

    asyncio.run(run())
