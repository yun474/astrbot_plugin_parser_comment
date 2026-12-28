"""HE-AAC 音频转换"""

from __future__ import annotations

import asyncio
import importlib
import sys

import pytest
from stubs import install_stubs


@pytest.fixture
def compat(monkeypatch):
    install_stubs(monkeypatch)
    monkeypatch.delitem(sys.modules, "core.media_compat", raising=False)
    return importlib.import_module("core.media_compat")


def _use_profile(monkeypatch, compat, *profiles):
    remaining = list(profiles)

    async def profile(_):
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    monkeypatch.setattr(compat, "_audio_profile", profile)


def test_he_aac_is_converted_in_place(compat, monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"old")
    _use_profile(monkeypatch, compat, "HE-AACv2")

    async def ffmpeg(cmd):
        assert "aac_low" in cmd
        from pathlib import Path

        Path(cmd[-1]).write_bytes(b"new")

    monkeypatch.setattr(compat, "exec_ffmpeg_cmd", ffmpeg)
    assert asyncio.run(compat.ensure_aac_lc(video)) == video
    assert video.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [video]


def test_failure_keeps_original(compat, monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"old")
    _use_profile(monkeypatch, compat, "HE-AAC")

    async def ffmpeg(_):
        raise RuntimeError("boom")

    monkeypatch.setattr(compat, "exec_ffmpeg_cmd", ffmpeg)
    asyncio.run(compat.ensure_aac_lc(video))
    assert video.read_bytes() == b"old"


@pytest.mark.parametrize("profile", ["LC", "", "HE-AAC|LC"])
def test_other_audio_is_untouched(compat, monkeypatch, tmp_path, profile):
    # 第三种情况：排队等锁期间，别的会话已经转好了
    video = tmp_path / "v.mp4"
    video.write_bytes(b"old")
    _use_profile(monkeypatch, compat, *profile.split("|"))

    async def ffmpeg(_):
        raise AssertionError("不应转码")

    monkeypatch.setattr(compat, "exec_ffmpeg_cmd", ffmpeg)
    asyncio.run(compat.ensure_aac_lc(video))
