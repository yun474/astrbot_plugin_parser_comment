"""多图拼长图: 从上到下依次排列, 始终只出一张

给官 Bot 这类不能合并转发的场景用。所有图片缩放到同一宽度, 图片太多或体积超限时
降低整张图的质量和宽度, 不再分成几张。
"""

import asyncio
import hashlib
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from astrbot.api import logger
from PIL import Image

GAP = 8
"""图片之间的留白"""
BG_COLOR = (255, 255, 255)
MAX_WIDTH = 1440
"""手机上看足够清楚, 再宽只会让体积和内存翻倍"""
MAX_HEIGHT = 30_000
"""JPEG 最高 65535 像素, 再高部分手机也打不开"""
MAX_BYTES = 7 * 1024 * 1024
"""官方接口图片只能 base64 直传, 编码后不能超过 10 MB"""
QUALITIES = (95, 90, 85, 80)


async def stitch_gallery(paths: list[Path], cache_dir: Path) -> Path | None:
    """按顺序拼成一张长图, 失败返回 None"""
    # 素材文件名本身就是按资源算的, 同一组图拼出来的结果可以复用
    seed = "single-v1|" + "|".join(p.name for p in paths)
    digest = hashlib.sha256(seed.encode()).hexdigest()[:16]
    output = cache_dir / f"gallery_{digest}.jpg"
    if output.exists():
        return output
    try:
        return await asyncio.to_thread(_stitch, paths, output)
    except Exception as e:
        logger.error(f"图集拼图失败: {e}")
        return None


def _stitch(paths: list[Path], output: Path) -> Path:
    sizes = []
    for path in paths:
        with Image.open(path) as img:
            sizes.append(img.size)

    gaps = GAP * (len(paths) - 1)
    ratio = sum(height / width for width, height in sizes)
    width = min(MAX_WIDTH, max(w for w, _ in sizes), int((MAX_HEIGHT - gaps) / ratio))
    width = max(1, width)
    while True:
        canvas = _compose(paths, sizes, width)
        for quality in QUALITIES:
            data = _encode(canvas, quality)
            if len(data) <= MAX_BYTES or width == 1:
                # 先写临时文件, 中途失败留下的半张图不会被当成缓存
                temp = output.with_name(f"{output.stem}_{uuid4().hex[:8]}.tmp")
                temp.write_bytes(data)
                return temp.replace(output)
        # 体积大致和面积成正比, 多缩一点免得反复重试
        width = max(1, int(width * min(0.9, (MAX_BYTES / len(data)) ** 0.5 * 0.95)))


def _compose(paths: list[Path], sizes: list[tuple[int, int]], width: int):
    heights = [max(1, round(h * width / w)) for w, h in sizes]
    total = sum(heights) + GAP * (len(paths) - 1)
    canvas = Image.new("RGB", (width, total), BG_COLOR)
    y = 0
    for path, height in zip(paths, heights):
        with Image.open(path) as raw:
            # JPEG 可以直接按较小尺寸解码, 高清原图省一大半内存和时间
            raw.draft("RGB", (width, height))
            img = _flatten(raw)
        if img.size != (width, height):
            img = img.resize((width, height), Image.Resampling.LANCZOS)
        canvas.paste(img, (0, y))
        y += height + GAP
    return canvas


def _encode(canvas: Image.Image, quality: int) -> bytes:
    buffer = BytesIO()
    # 关闭色度抽样, 彩色文字边缘不发虚
    canvas.save(buffer, "JPEG", quality=quality, subsampling=0)
    return buffer.getvalue()


def _flatten(img: Image.Image) -> Image.Image:
    """透明图铺白底, 动图取首帧"""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, BG_COLOR)
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img.convert("RGB")
