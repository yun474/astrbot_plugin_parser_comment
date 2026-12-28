"""把图集 (静态图 + 实况片段) 按原顺序合成为单个 MP4, 可附带原作品配乐

抖音、微博、小红书、小黑盒、B站、快手共用。没有配乐时保留实况片段自己的声音。
"""

import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from msgspec import Struct

from .data import ImageContent, VideoContent
from .exception import ParseException

STILL_SECONDS = 2.0
"""静态图停留时长"""


class MusicClip(Struct):
    """图集配乐的截取位置（毫秒）与音量（百分比）。"""

    begin_time: int = 0
    end_time: int = 0
    volume: float = 100


async def _ffmpeg(args: list[str]) -> None:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=180)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(stderr.decode(errors="replace")[-1000:])


async def _probe(path: Path) -> tuple[float, bool]:
    """返回 (画面时长秒数, 有没有音轨); 没有 ffprobe 或读取失败时为 (0, False)"""
    try:
        process = await asyncio.create_subprocess_exec(
            *("ffprobe", "-v", "error", "-of", "json"),
            *("-show_entries", "format=duration:stream=codec_type,duration"),
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
        info = json.loads(stdout or b"{}")
        streams = info.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        # 实况的音轨可能比画面长, 以画面为准
        duration = float(
            video.get("duration") or (info.get("format") or {}).get("duration") or 0
        )
    except (OSError, ValueError):
        return 0.0, False
    return duration, any(s.get("codec_type") == "audio" for s in streams)


def _clip_args(
    path: Path,
    output: Path,
    *,
    still: bool,
    size: str,
    seconds: float,
    sound: bool | None,
) -> list[str]:
    """把一项素材转成统一规格的片段

    Args:
        seconds: 片段时长, 0 表示不清楚
        sound: None 不带音轨; True 用片段原声; False 补一条静音音轨
    """
    args = ["-loop", "1", "-framerate", "30"] if still else []
    args += ["-i", str(path)]
    if sound is False:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    args += ["-map", "0:v:0"]
    if sound is None:
        args += ["-an"]
    else:
        # 音轨补齐到和画面一样长, 各段拼起来才不会错位
        args += ["-map", "0:a:0" if sound else "1:a:0", "-af", "apad"]
        args += ["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"]
    if still or sound is not None:
        args += ["-t", f"{seconds:g}"]
    return [
        *args,
        "-vf",
        f"scale={size}:force_original_aspect_ratio=decrease:force_divisible_by=2:out_color_matrix=bt709:out_range=tv,"
        f"pad={size}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,setpts=PTS-STARTPTS",
        *("-c:v", "libx264", "-preset", "veryfast", "-crf", "23"),
        *("-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709"),
        *("-color_trc", "bt709", "-color_range", "tv", "-threads", "2"),
        str(output),
    ]


async def merge_gallery_video(
    cfg,
    contents,
    duration: float | None = None,
    *,
    music_path: Path | None = None,
    music_info: MusicClip | None = None,
    platform: str = "douyin",
    label: str = "抖音",
    landscape: bool = False,
) -> VideoContent:
    """合成失败明确报错，不退回逐条发送，避免意外刷屏。

    Args:
        duration: 合成后的总时长，不清楚时留空，由片段实际时长相加
        landscape: 素材全是横图时用横屏画布
    """
    paths = await asyncio.gather(
        *(c.get_path() for c in contents), return_exceptions=True
    )
    if any(isinstance(p, BaseException) for p in paths):
        raise ParseException(f"{label}图集部分素材下载失败，无法合并视频，请稍后重试")
    stills = [isinstance(c, ImageContent) for c in contents]
    probes = await asyncio.gather(
        *(_probe(p) for p, still in zip(paths, stills) if not still)
    )
    if duration is None:
        duration = STILL_SECONDS * sum(stills) + sum(p[0] for p in probes)
    if duration > cfg.max_duration:
        raise ParseException(f"{label}图集合并后时长超过配置限制")

    # 配置与源文件共同参与缓存标识，避免复用不同素材或旧编码产物。
    size = "1280:720" if landscape else "720:1280"
    fingerprint = f"{size}-30fps-still2s-bgm-v4|" + "|".join(
        f"{type(c).__name__}:{p}:{p.stat().st_size}:{p.stat().st_mtime_ns}"
        for c, p in zip(contents, paths)
    )
    clip = music_info or MusicClip()
    if music_path:
        fingerprint += f"|{music_path}:{music_path.stat().st_size}:{music_path.stat().st_mtime_ns}:{clip}"
    digest = hashlib.sha256(fingerprint.encode()).hexdigest()[:20]
    output = cfg.cache_dir / f"{platform}_gallery_{digest}.mp4"
    try:
        if not output.exists():
            with TemporaryDirectory(
                prefix=f"{platform}_gallery_", dir=cfg.cache_dir
            ) as temp:
                work = Path(temp)
                # 有配乐时只放配乐; 没有配乐才保留实况原声, 静态图补静音
                keep_sound = music_path is None and any(p[1] for p in probes)
                if any(p[0] <= 0 for p in probes):
                    keep_sound = False
                sounds = iter(probes)
                for i, (path, still) in enumerate(zip(paths, stills)):
                    seconds, has_sound = (
                        (STILL_SECONDS, False) if still else next(sounds)
                    )
                    await _ffmpeg(
                        _clip_args(
                            path,
                            work / f"{i}.mp4",
                            still=still,
                            size=size,
                            seconds=seconds,
                            sound=has_sound if keep_sound else None,
                        )
                    )
                playlist = work / "concat.txt"
                playlist.write_text(
                    "".join(f"file '{i}.mp4'\n" for i in range(len(paths))),
                    encoding="utf-8",
                )
                merged = work / "merged.mp4"
                concat_args = [
                    "-f",
                    "concat",
                    "-safe",
                    "1",
                    "-i",
                    str(playlist),
                ]
                if music_path:
                    audio = work / "bgm.m4a"
                    audio_args = [
                        "-ss",
                        str(max(0, clip.begin_time) / 1000),
                        "-i",
                        str(music_path),
                    ]
                    if clip.end_time > clip.begin_time:
                        audio_args += [
                            "-t",
                            str((clip.end_time - clip.begin_time) / 1000),
                        ]
                    audio_args += [
                        "-vn",
                        "-af",
                        f"volume={max(0, clip.volume) / 100}",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        str(audio),
                    ]
                    await _ffmpeg(audio_args)
                    concat_args += [
                        "-stream_loop",
                        "-1",
                        "-i",
                        str(audio),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-shortest",
                    ]
                concat_args += ["-c", "copy", "-movflags", "+faststart", str(merged)]
                await _ffmpeg(concat_args)
                if merged.stat().st_size > cfg.max_size:
                    raise ParseException(f"{label}图集合并视频超过资源大小限制")
                merged.replace(output)
        if output.stat().st_size > cfg.max_size:
            raise ParseException(f"{label}图集合并视频超过资源大小限制")
        return VideoContent(output, duration=duration)
    except (OSError, RuntimeError, asyncio.TimeoutError) as e:
        raise ParseException(f"{label}图集合并失败，请检查 FFmpeg 是否可用：{e}") from e
