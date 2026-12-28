"""多图拼长图: 从上到下依次排列, 不缩小原图

给官 Bot 这类不能合并转发的场景用。宽度不一致时窄图放大对齐最宽的一张,
原图像素不丢失; 单张长图过高或过大时自动分成多张。
"""

import asyncio
import hashlib
from io import BytesIO
from pathlib import Path

from astrbot.api import logger
from PIL import Image

GAP = 8
"""图片之间的留白"""
BG_COLOR = (255, 255, 255)
MAX_HEIGHT = 30_000
"""JPEG 最高 65535 像素, 再高部分手机也打不开"""
MAX_PIXELS = 60_000_000
MAX_BYTES = 7 * 1024 * 1024
"""官方接口图片只能 base64 直传, 编码后不能超过 10 MB"""
MAX_WIDTH_RATIO = 2
"""同一张长图里最宽与最窄图片的宽度比上限, 避免小图被过度放大"""
MAX_PAGES = 3
"""官方接口一条消息只能回复 5 次, 张数超出时才逐档降低 JPEG 质量"""
QUALITIES = (95, 90, 85)


async def stitch_gallery(paths: list[Path], cache_dir: Path) -> list[Path] | None:
    """按顺序拼成一张或多张长图, 失败返回 None"""
    # 素材文件名本身就是按资源算的, 同一组图拼出来的结果可以复用
    seed = "vertical-v1|" + "|".join(p.name for p in paths)
    digest = hashlib.sha256(seed.encode()).hexdigest()[:16]
    try:
        return await asyncio.to_thread(_stitch, paths, cache_dir / f"gallery_{digest}")
    except Exception as e:
        logger.error(f"图集拼图失败: {e}")
        return None


def _stitch(paths: list[Path], stem: Path) -> list[Path]:
    cached = sorted(
        stem.parent.glob(f"{stem.name}_*.jpg"), key=lambda p: int(p.stem.split("_")[-2])
    )
    if cached and len(cached) == int(cached[0].stem.rsplit("_", 1)[-1]):
        return cached

    sizes = []
    for path in paths:
        with Image.open(path) as img:
            sizes.append(img.size)
    groups = _split_pages(sizes)
    pages: list[bytes] = []
    for quality in QUALITIES:
        pages = [
            page for group in groups for page in _encode(paths, sizes, group, quality)
        ]
        if len(pages) <= max(MAX_PAGES, len(groups)):
            break

    outputs = []
    for i, page in enumerate(pages, 1):
        # 文件名带总张数, 中途失败留下的半套不会被当成完整结果
        output = stem.with_name(f"{stem.name}_{i}_{len(pages)}.jpg")
        output.write_bytes(page)
        outputs.append(output)
    return outputs


def _split_pages(sizes: list[tuple[int, int]]) -> list[list[int]]:
    """按高度、像素总量和宽度差距把图片下标分页"""
    groups: list[list[int]] = []
    for i in range(len(sizes)):
        if groups and _fits(sizes, [*groups[-1], i]):
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def _fits(sizes: list[tuple[int, int]], group: list[int]) -> bool:
    widths = [sizes[i][0] for i in group]
    if max(widths) > min(widths) * MAX_WIDTH_RATIO:
        return False
    width, height = _canvas_size(sizes, group)
    return height <= MAX_HEIGHT and width * height <= MAX_PIXELS


def _canvas_size(sizes: list[tuple[int, int]], group: list[int]) -> tuple[int, int]:
    width = max(sizes[i][0] for i in group)
    height = sum(round(sizes[i][1] * width / sizes[i][0]) for i in group)
    return width, height + GAP * (len(group) - 1)


def _encode(paths, sizes, group: list[int], quality: int) -> list[bytes]:
    """拼好一页并编码, 体积超限时对半拆开"""
    width, height = _canvas_size(sizes, group)
    canvas = Image.new("RGB", (width, height), BG_COLOR)
    y = 0
    for i in group:
        with Image.open(paths[i]) as raw:
            img = _flatten(raw)
        if img.width != width:
            img = img.resize(
                (width, round(img.height * width / img.width)), Image.Resampling.LANCZOS
            )
        canvas.paste(img, (0, y))
        y += img.height + GAP

    buffer = BytesIO()
    # 关闭色度抽样, 彩色文字边缘不发虚
    canvas.save(buffer, "JPEG", quality=quality, subsampling=0)
    if buffer.tell() <= MAX_BYTES or len(group) == 1:
        return [buffer.getvalue()]
    middle = len(group) // 2
    return [
        *_encode(paths, sizes, group[:middle], quality),
        *_encode(paths, sizes, group[middle:], quality),
    ]


def _flatten(img: Image.Image) -> Image.Image:
    """透明图铺白底, 动图取首帧"""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, BG_COLOR)
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img.convert("RGB")
