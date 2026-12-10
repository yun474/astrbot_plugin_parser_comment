"""官 Bot 模式: 超过可播放上限的视频改为文件发送"""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

import pytest

pytest.importorskip("aiohttp")
pytest.importorskip("yt_dlp")

from stubs import install_stubs


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch):
    install_stubs(monkeypatch)
    sender = importlib.import_module("core.sender")
    data = importlib.import_module("core.data")
    return sender, data


def build_segments(modules, tmp_path, threshold, size):
    sender_module, data = modules
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * size)
    cfg = SimpleNamespace(video_file_threshold=threshold, show_download_fail_tip=True)
    sender = sender_module.MessageSender(cfg, renderer=None)
    segs = []
    asyncio.run(
        sender._append_content_segments(
            segs, data.VideoContent(video), inline_images=False, heavy_mode=True
        )
    )
    return segs


@pytest.mark.parametrize(
    ("threshold", "size", "kind"),
    [
        (1024, 2048, "File"),  # 超过可播放上限 -> 文件
        (1024, 1024, "Video"),  # 刚好等于上限仍是视频
        (None, 2048, "Video"),  # 非官 Bot 模式不转文件
    ],
)
def test_oversized_video_sent_as_file(modules, tmp_path, threshold, size, kind):
    segs = build_segments(modules, tmp_path, threshold, size)
    assert [type(seg).__name__ for seg in segs] == [kind]
    if kind == "File":
        assert segs[0].kwargs["name"] == "v.mp4"
        assert segs[0].kwargs["file"].startswith("file:")
