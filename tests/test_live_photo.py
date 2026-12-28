"""实况图集: 合成视频、逐条发送、失败退回静态图"""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs

msgspec = pytest.importorskip("msgspec")


@pytest.fixture
def m(monkeypatch):
    install_stubs(monkeypatch)
    for name in ("core.gallery_video", "core.live_photo"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return SimpleNamespace(
        data=importlib.import_module("core.data"),
        live=importlib.import_module("core.live_photo"),
        video=importlib.import_module("core.gallery_video"),
        exc=importlib.import_module("core.exception"),
    )


def make_parser(m, **cfg):
    parser = SimpleNamespace(
        cfg=SimpleNamespace(),
        mycfg=SimpleNamespace(
            **{"live_photo_enable": None, "live_photo_merge_video": None, **cfg}
        ),
        platform=SimpleNamespace(name="weibo", display_name="微博"),
        headers={},
        proxy=None,
        downloader=SimpleNamespace(download_audio=AsyncMock(return_value="bgm")),
        _split_mirrors=lambda u: (u, []) if isinstance(u, str) else (u[0], u[1:]),
    )
    parser.create_image_contents = lambda urls, headers: [
        m.data.ImageContent(Path(str(u))) for u in urls
    ]
    parser.create_dynamic_contents = lambda urls, headers: [
        m.data.DynamicContent(Path(str(u))) for u in urls
    ]
    return parser


def names(contents):
    return [(type(c).__name__, c.path_task.name) for c in contents]


def test_live_gallery_modes(m, monkeypatch):
    item = m.live.GalleryItem
    items = [item("a.jpg", None, 1, 2), item("b.jpg", "b.mov", 1, 2)]
    merged = AsyncMock(return_value=m.data.VideoContent(Path("m.mp4")))
    monkeypatch.setattr(m.live, "merge_gallery_video", merged)
    run = lambda parser, *a, **k: asyncio.run(m.live.build_gallery(parser, *a, **k))  # noqa: E731

    [video] = run(make_parser(m), items, music_url=["x.mp3", "y.mp3"])
    assert video.path_task.name == "m.mp4" and video.cover.name == "a.jpg"
    assert names(merged.await_args.args[1]) == [
        ("ImageContent", "a.jpg"),
        ("DynamicContent", "b.mov"),
    ]
    assert merged.await_args.kwargs["music_path"] == "bgm"
    assert merged.await_args.kwargs["landscape"] is False

    # 关闭合成: 按原顺序逐条发送
    assert names(run(make_parser(m, live_photo_merge_video=False), items)) == [
        ("ImageContent", "a.jpg"),
        ("DynamicContent", "b.mov"),
    ]
    # 关闭实况、或者本来就没有实况: 只发静态图
    statics = [("ImageContent", "a.jpg"), ("ImageContent", "b.jpg")]
    assert names(run(make_parser(m, live_photo_enable=False), items)) == statics
    # 合成失败退回静态图
    merged.side_effect = m.exc.ParseException("没有 FFmpeg")
    assert names(run(make_parser(m), items)) == statics


def test_static_gallery_merges_only_when_asked(m, monkeypatch):
    items = [m.live.GalleryItem(f"{i}.jpg", None, 4, 3) for i in range(3)]
    merged = AsyncMock(return_value=m.data.VideoContent(Path("m.mp4")))
    monkeypatch.setattr(m.live, "merge_gallery_video", merged)
    parser = make_parser(m)
    contents = asyncio.run(m.live.build_gallery(parser, items, music_url="x.mp3"))
    assert len(contents) == 3
    parser.downloader.download_audio.assert_not_called()
    [video] = asyncio.run(
        m.live.build_gallery(parser, items, music_url="x.mp3", merge_stills=True)
    )
    assert video.path_task.name == "m.mp4"
    assert merged.await_args.kwargs["landscape"] is True


def test_platform_live_fields(m):
    weibo = importlib.import_module("core.parsers.weibo")
    pic = msgspec.convert(
        {
            "url": "s.jpg",
            "large": {"url": "l.jpg", "geo": {"width": "1087", "height": 1449}},
            "videoSrc": "a.mov",
            "type": "livephoto",
        },
        type=weibo.Pic,
    )
    assert pic.gallery_item == m.live.GalleryItem("l.jpg", "a.mov", 1087, 1449)
    pic.type = "gifvideos"
    assert pic.gallery_item.video is None

    xhs = importlib.import_module("core.parsers.xhs.model")
    raw = {
        "fileId": "f",
        "livePhoto": True,
        "stream": {"h264": [{"masterUrl": "m.mp4", "backupUrls": ["b.mp4"]}]},
    }
    assert msgspec.convert(raw, type=xhs.Image).live_urls == ["m.mp4", "b.mp4"]
    raw["livePhoto"] = False
    assert msgspec.convert(raw, type=xhs.Image).live_urls == []


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg"
)
def test_merge_keeps_live_sound_in_place(m, tmp_path):
    """没有配乐时, 实况原声要落在自己那一段, 静态图那段是静音"""
    pil = pytest.importorskip("PIL.Image")
    still, live = tmp_path / "a.png", tmp_path / "b.mov"
    pil.new("RGB", (64, 32), "red").save(still)
    subprocess.check_call(
        [
            *(
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=lime:s=64x32:d=1.5",
            ),
            *("-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264"),
            str(live),
        ]
    )
    cfg = SimpleNamespace(cache_dir=tmp_path, max_size=1 << 24, max_duration=60)
    contents = [
        m.data.ImageContent(still),
        m.data.DynamicContent(live),
        m.data.ImageContent(still),
    ]
    result = asyncio.run(
        m.video.merge_gallery_video(
            cfg, contents, platform="weibo", label="微博", landscape=True
        )
    )
    path = result.path_task
    assert path.name.startswith("weibo_gallery_")
    assert result.duration == pytest.approx(5.5, abs=0.1)
    info = json.loads(
        subprocess.check_output(
            [
                *("ffprobe", "-v", "error", "-of", "json"),
                *("-show_streams", "-show_format", str(path)),
            ]
        )
    )
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1280, 720)
    assert float(info["format"]["duration"]) == pytest.approx(5.5, abs=0.2)

    def loudness(start: float) -> float:
        raw = subprocess.check_output(
            [
                *("ffmpeg", "-v", "error", "-ss", str(start), "-t", "0.4"),
                *("-i", str(path), "-vn", "-f", "s16le", "-ac", "1", "pipe:1"),
            ]
        )
        samples = memoryview(raw).cast("h")
        return max(map(abs, samples), default=0)

    assert loudness(1) < 50 and loudness(4.5) < 50
    assert loudness(2.4) > 1000


def test_xiaoheihe_live_blocks(m):
    module = importlib.import_module("core.parsers.xiaoheihe")
    parser = object.__new__(module.XiaoheiheParser)
    url = "https://imgheybox.max-c.com/bbs/1.jpg?x=1"
    text = json.dumps(
        [{"type": "img", "url": url, "live_url": "https://v/1.mp4"}, {"type": "text"}]
    )
    assert parser._live_urls({"text": text}) == {
        "https://imgheybox.max-c.com/bbs/1.jpg": "https://v/1.mp4"
    }
    assert parser._live_urls({"text": "纯文字"}) == {}
