from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")
pytest.importorskip("apilmoji")
pytest.importorskip("aiohttp")
pytest.importorskip("yt_dlp")

from PIL import Image

from stubs import install_stubs


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch):
    logs = install_stubs(monkeypatch)
    render = importlib.import_module("core.render")
    sender = importlib.import_module("core.sender")
    data = importlib.import_module("core.data")
    return render, sender, data, logs


def make_cfg(tmp_path: Path, threshold: int = 4):
    return SimpleNamespace(
        emoji_cdn="https://example.invalid/",
        emoji_style="FACEBOOK",
        cache_dir=tmp_path,
        image_merge_threshold=threshold,
        show_download_fail_tip=True,
    )


def write_images(tmp_path: Path) -> list[Path]:
    specs = [
        ("a.jpg", "RGB", (1200, 1600)),  # 竖图
        ("b.png", "RGBA", (800, 400)),  # 透明横图
        ("c.jpg", "RGB", (300, 300)),  # 小方图
        ("d.jpg", "RGB", (500, 3000)),  # 超长图
        ("e.jpg", "RGB", (1920, 1080)),
    ]
    paths = []
    for name, mode, size in specs:
        img = Image.new(
            mode, size, (200, 80, 80, 128) if mode == "RGBA" else (80, 120, 200)
        )
        path = tmp_path / name
        img.save(path)
        paths.append(path)
    return paths


def solid(path: Path, size: tuple[int, int], color) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def test_stitch_is_single_column_at_original_width(modules, tmp_path):
    gallery = importlib.import_module("core.gallery_image")
    colors = [(200, 0, 0), (0, 200, 0), (0, 0, 200), (200, 200, 0), (0, 200, 200)]
    paths = [
        solid(tmp_path / f"{i}.png", (1080, 1440), c) for i, c in enumerate(colors)
    ]

    pages = asyncio.run(gallery.stitch_gallery(paths, tmp_path))
    assert len(pages) == 1
    with Image.open(pages[0]) as img:
        # 每张图保持 1080x1440, 从上到下按顺序排列
        assert img.size == (1080, 1440 * 5 + gallery.GAP * 4)
        for i, color in enumerate(colors):
            pixel = img.getpixel((540, i * (1440 + gallery.GAP) + 720))
            assert all(abs(a - b) <= 3 for a, b in zip(pixel, color))
    # 同一组图直接复用
    assert asyncio.run(gallery.stitch_gallery(paths, tmp_path)) == pages


def test_stitch_widens_narrow_images_and_splits_pages(modules, tmp_path, monkeypatch):
    gallery = importlib.import_module("core.gallery_image")
    paths = [
        solid(tmp_path / "a.png", (1200, 1600), "red"),
        solid(tmp_path / "b.png", (800, 400), "green"),
        solid(tmp_path / "c.png", (300, 300), "blue"),  # 差距过大, 不放大到 1200
    ]
    pages = asyncio.run(gallery.stitch_gallery(paths, tmp_path))
    sizes = []
    for page in pages:
        with Image.open(page) as img:
            sizes.append(img.size)
    assert sizes == [(1200, 1600 + gallery.GAP + 600), (300, 300)]

    # 超过高度上限时分页
    monkeypatch.setattr(gallery, "MAX_HEIGHT", 3300)
    tall = [solid(tmp_path / f"t{i}.png", (1080, 1600), "red") for i in range(5)]
    assert len(asyncio.run(gallery.stitch_gallery(tall, tmp_path))) == 3
    # 超过体积上限时对半拆开, 一张都不丢
    monkeypatch.setattr(gallery, "MAX_HEIGHT", 30_000)
    monkeypatch.setattr(gallery, "MAX_BYTES", 1)
    small = [solid(tmp_path / f"s{i}.png", (100, 100), "red") for i in range(5)]
    assert len(asyncio.run(gallery.stitch_gallery(small, tmp_path))) == 5


def test_merge_gallery_replaces_images_with_long_images(modules, tmp_path):
    _, sender_module, data, _ = modules
    render = importlib.import_module("core.render")
    cfg = make_cfg(tmp_path, threshold=4)
    sender = sender_module.MessageSender(cfg, render.Renderer(cfg))
    paths = write_images(tmp_path)
    contents = [
        data.TextContent("标题"),
        *[data.ImageContent(p) for p in paths],
        data.VideoContent(tmp_path / "v.mp4"),
    ]

    merged = asyncio.run(sender._merge_gallery(contents))
    kinds = [type(c).__name__ for c in merged]
    # 宽度差距过大的图分在不同长图里, 顺序不变
    assert kinds == ["TextContent", *["ImageContent"] * (len(kinds) - 2), "VideoContent"]
    assert len(kinds) < 2 + len(paths)
    assert merged[1].path_task.name.startswith("gallery_")


def test_merge_gallery_respects_threshold(modules, tmp_path):
    _, sender_module, data, _ = modules
    render = importlib.import_module("core.render")
    cfg = make_cfg(tmp_path, threshold=5)
    sender = sender_module.MessageSender(cfg, render.Renderer(cfg))
    contents = [data.ImageContent(p) for p in write_images(tmp_path)]

    assert asyncio.run(sender._merge_gallery(contents)) is contents
    cfg.image_merge_threshold = 0
    assert asyncio.run(sender._merge_gallery(contents)) is contents
