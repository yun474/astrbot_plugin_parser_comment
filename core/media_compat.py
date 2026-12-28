"""发送前的媒体兼容处理"""

import asyncio
from pathlib import Path
from uuid import uuid4

from astrbot.api import logger

from .utils import exec_ffmpeg_cmd, safe_unlink

_VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".m4v"})
# 同一缓存文件可能同时发往多个会话，转码串行执行，后来者直接用转好的文件
_convert_lock = asyncio.Lock()


async def _audio_profile(path: Path) -> str:
    """读取首条音轨的编码规格；没有 ffprobe 或读取失败时返回空串"""
    try:
        process = await asyncio.create_subprocess_exec(
            *("ffprobe", "-v", "error", "-select_streams", "a:0"),
            *("-show_entries", "stream=profile", "-of", "csv=p=0"),
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
    except OSError:
        return ""
    return stdout.decode(errors="ignore").strip()


async def ensure_aac_lc(path: Path) -> Path:
    """把 HE-AAC 音轨转成 AAC-LC，画面原样复制

    抖音部分视频使用 HE-AAC / HE-AACv2 音频，QQ 客户端播放异常。
    转换后替换原缓存文件，失败时照常发送原文件。
    """
    if path.suffix.lower() not in _VIDEO_SUFFIXES:
        return path
    if not (await _audio_profile(path)).startswith("HE-AAC"):
        return path

    async with _convert_lock:
        if not (await _audio_profile(path)).startswith("HE-AAC"):
            return path
        temp = path.with_name(f"{path.stem}.{uuid4().hex[:8]}.tmp{path.suffix}")
        try:
            await exec_ffmpeg_cmd(
                [
                    *("ffmpeg", "-y", "-v", "error", "-i", str(path)),
                    *("-map", "0:v?", "-map", "0:a:0", "-c:v", "copy"),
                    *("-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k"),
                    *("-movflags", "+faststart", str(temp)),
                ]
            )
            await asyncio.to_thread(temp.replace, path)
            logger.info(f"已将 HE-AAC 音频转为 AAC-LC: {path.name}")
        except (RuntimeError, OSError) as e:
            logger.warning(f"HE-AAC 音频转换失败, 使用原文件: {path.name}, {e}")
            await safe_unlink(temp)
    return path
