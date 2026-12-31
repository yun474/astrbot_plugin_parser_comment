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


def make_cfg(tmp_path: Path, threshold: int = 2):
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

    page = asyncio.run(gallery.stitch_gallery(paths, tmp_path))
    with Image.open(page) as img:
        # 每张图保持 1080x1440, 从上到下按顺序排列
        assert img.size == (1080, 1440 * 5 + gallery.GAP * 4)
        for i, color in enumerate(colors):
            pixel = img.getpixel((540, i * (1440 + gallery.GAP) + 720))
            assert all(abs(a - b) <= 3 for a, b in zip(pixel, color))
    # 同一组图直接复用
    assert asyncio.run(gallery.stitch_gallery(paths, tmp_path)) == page


def test_stitch_always_outputs_one_page(modules, tmp_path, monkeypatch):
    gallery = importlib.import_module("core.gallery_image")

    def size(paths):
        with Image.open(asyncio.run(gallery.stitch_gallery(paths, tmp_path))) as img:
            return img.size

    # 尺寸差距再大也放大到同一宽度, 拼在一起
    mixed = [
        solid(tmp_path / "a.png", (1200, 1600), "red"),
        solid(tmp_path / "b.png", (800, 400), "green"),
        solid(tmp_path / "c.png", (300, 300), "blue"),
    ]
    assert size(mixed) == (1200, 1600 + 600 + 1200 + gallery.GAP * 2)
    # 高清大图缩到宽度上限
    huge = [solid(tmp_path / f"h{i}.jpg", (4896, 6528), "red") for i in range(3)]
    assert size(huge) == (1440, 1920 * 3 + gallery.GAP * 2)
    # 总高超限时整体缩窄
    tall = [solid(tmp_path / f"t{i}.png", (1080, 1920), "red") for i in range(18)]
    width, height = size(tall)
    assert 900 < width < 1000 and height <= gallery.MAX_HEIGHT + len(tall)
    # 体积超限时继续缩小, 仍然只有一张
    noisy = []
    for i in range(3):
        path = tmp_path / f"n{i}.png"
        Image.effect_noise((600, 600), 100).save(path)
        noisy.append(path)
    monkeypatch.setattr(gallery, "MAX_BYTES", 200_000)
    page = asyncio.run(gallery.stitch_gallery(noisy, tmp_path))
    assert page.stat().st_size <= 200_000
    assert not list(tmp_path.glob("*.tmp"))


def test_merge_gallery_keeps_comment_card_separate(modules, tmp_path):
    _, sender_module, data, _ = modules
    render = importlib.import_module("core.render")
    cfg = make_cfg(tmp_path)
    sender = sender_module.MessageSender(cfg, render.Renderer(cfg))
    paths = write_images(tmp_path)
    contents = [
        data.TextContent("标题"),
        *[data.ImageContent(p) for p in paths],
        data.VideoContent(tmp_path / "v.mp4"),
        data.ImageContent(tmp_path / "comments.jpg", standalone=True),
    ]

    merged = asyncio.run(sender._merge_gallery(contents))
    kinds = [type(c).__name__ for c in merged]
    assert kinds == ["TextContent", "ImageContent", "VideoContent", "ImageContent"]
    assert merged[1].path_task.name.startswith("gallery_")
    assert merged[3] is contents[-1]

    # 两张图加一张评论图不算超过阈值
    pair = [*contents[1:3], contents[-1]]
    assert asyncio.run(sender._merge_gallery(pair)) is pair

    # 图文混排的配文跟在长图后面, 不会丢
    mixed = [data.GraphicsContent(p, text=f"第{i}段") for i, p in enumerate(paths[:3])]
    merged = asyncio.run(sender._merge_gallery(mixed))
    assert [getattr(c, "text", None) for c in merged] == [None, "第0段", "第1段", "第2段"]


def test_merge_gallery_respects_threshold(modules, tmp_path):
    _, sender_module, data, _ = modules
    render = importlib.import_module("core.render")
    cfg = make_cfg(tmp_path, threshold=5)
    sender = sender_module.MessageSender(cfg, render.Renderer(cfg))
    contents = [data.ImageContent(p) for p in write_images(tmp_path)]

    assert asyncio.run(sender._merge_gallery(contents)) is contents
    cfg.image_merge_threshold = 0
    assert asyncio.run(sender._merge_gallery(contents)) is contents
