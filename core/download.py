from asyncio import (
    CancelledError,
    Task,
    TimeoutError,
    create_task,
    current_task,
    gather,
    shield,
    sleep,
    to_thread,
)
from collections.abc import Callable, Coroutine, Sequence
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec, TypeVar
from uuid import uuid4

import aiofiles
import yt_dlp
from aiohttp import ClientError, ClientPayloadError, ClientSession, ClientTimeout
from astrbot.api import logger
from msgspec import Struct, convert
from tqdm.asyncio import tqdm
from yarl import URL

from .config import PluginConfig
from .constants import COMMON_HEADER
from .exception import (
    DownloadException,
    DurationLimitException,
    ParseException,
    SizeLimitException,
    ZeroSizeException,
)
from .utils import (
    LimitedSizeDict,
    exec_ffmpeg_cmd,
    generate_file_name,
    merge_av,
    safe_unlink,
)

P = ParamSpec("P")
T = TypeVar("T")

MEDIA_SUFFIXES = frozenset(
    {
        ".mp4",
        ".mov",
        ".webm",
        ".mp3",
        ".m4a",
        ".flac",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
    }
)


def auto_task(func: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, Task[T]]:
    """装饰器：自动将异步函数调用转换为 Task, 完整保留类型提示"""

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> Task[T]:
        coro = func(*args, **kwargs)
        name = " | ".join(str(arg) for arg in args if isinstance(arg, str))
        task = create_task(coro, name=func.__name__ + " | " + name)
        # 封面、头像等任务可能无人 await，标记异常已取回，避免 asyncio 在回收时刷屏
        task.add_done_callback(_retrieve_exception)
        return task

    return wrapper


def _retrieve_exception(task: Task) -> None:
    if not task.cancelled():
        task.exception()


def _resume_headers(headers: dict[str, str], start: int) -> dict[str, str]:
    """从 start 处续传的请求头, 替换掉平台自带的 Range"""
    if not start:
        return headers
    kept = {k: v for k, v in headers.items() if k.lower() != "range"}
    return {**kept, "Range": f"bytes={start}-"}


def _supports_range(response) -> bool:
    """服务器允许续传; 压缩传输的长度对不上原文件, 不能续"""
    return "Content-Encoding" not in response.headers and (
        response.status == 206 or response.headers.get("Accept-Ranges") == "bytes"
    )


def _can_resume(response, start: int, total: int) -> bool:
    """续传响应是否正好接在已下载部分后面; 换到别的镜像时靠总大小确认是同一个文件"""
    return response.status == 206 and response.headers.get(
        "Content-Range", ""
    ).startswith(f"bytes {start}-{total - 1}/{total}")


def _request_url(url: str) -> URL | str:
    """保持直链原有的百分号编码

    aiohttp 默认会把查询参数里的 %2F 之类还原再编码，按原始串校验签名的 CDN 会返回 403。
    含空格或非 ASCII 字符的链接本身没编码过，仍交给 aiohttp 处理。
    """
    if url.isascii() and not any(char.isspace() for char in url):
        return URL(url, encoded=True)
    return url


def describe_error(exc: BaseException) -> str:
    """把异常压成一句话，用于日志和用户提示"""
    text = str(exc) or type(exc).__name__
    return text if len(text) <= 120 else text[:117] + "..."


class VideoInfo(Struct):
    title: str
    """标题"""
    channel: str
    """频道名称"""
    uploader: str
    """上传者 id"""
    duration: int
    """时长"""
    thumbnail: str
    """封面图片"""
    description: str
    """简介"""
    channel_id: str
    """频道 id"""
    timestamp: int | None = None
    """发布时间戳, 部分站点只给 upload_date"""
    upload_date: str | None = None
    """发布日期 YYYYMMDD"""
    uploader_id: str | None = None
    """油管频道的 @handle"""
    channel_is_verified: bool | None = None
    channel_follower_count: int | None = None
    view_count: int | None = None
    like_count: int | None = None
    comment_count: int | None = None
    webpage_url: str | None = None
    id: str = ""
    extractor_key: str = ""

    @property
    def author_name(self) -> str:
        return f"{self.channel}@{self.uploader}"

    def file_stem(self, url: str) -> str:
        """按站点 + 视频 id 命名, 分享链接带的 si / igsh 之类追踪参数不影响缓存命中"""
        if self.id and self.extractor_key:
            return f"{self.extractor_key}_{self.id}".replace("/", "_")
        return generate_file_name(url)


class Downloader:
    """下载器，支持youtube-dlp 和 流式下载"""

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.default_headers: dict[str, str] = COMMON_HEADER.copy()
        # 视频信息缓存
        self.info_cache: LimitedSizeDict[str, VideoInfo] = LimitedSizeDict()
        # 正在下载中的文件 -> 下载任务，同一文件只下载一次
        self._inflight: dict[Path, Task[Path]] = {}
        # 用于流式下载的客户端
        # 跳转地址同样保持原始编码，见 _request_url
        self.client = ClientSession(
            timeout=ClientTimeout(total=self.cfg.download_timeout),
            requote_redirect_url=False,
        )

    async def close(self):
        """关闭网络客户端"""
        await self.client.close()

    @auto_task
    async def streamd(
        self,
        url: str,
        *,
        file_name: str | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        backup_urls: Sequence[str] = (),
    ) -> Path:
        """流式下载

        Args:
            backup_urls: 同一资源的备用直链，主链接失败后按顺序轮换重试
        """
        if not file_name:
            file_name = generate_file_name(url)
        file_path = self.cfg.cache_dir / file_name
        # 如果文件存在，则直接返回
        if file_path.exists():
            return file_path
        # 同一文件正在下载时复用该任务，避免读到写了一半的文件
        if (inflight := self._inflight.get(file_path)) is not None:
            return await shield(inflight)
        self._inflight[file_path] = current_task()  # type: ignore[assignment]
        try:
            return await self._streamd(
                [url, *backup_urls], file_path, headers or self.default_headers, proxy
            )
        finally:
            self._inflight.pop(file_path, None)

    async def _streamd(
        self,
        urls: list[str],
        file_path: Path,
        headers: dict[str, str],
        proxy: str | None,
    ) -> Path:
        # 先写入 .part 临时文件，下载完整后再改名，保证缓存目录里只有完整文件
        part_path = file_path.with_name(file_path.name + ".part")
        max_bytes = self.cfg.max_size
        attempts = max(self.cfg.download_retry_times + 1, len(urls))
        # 断线后可以接着下的字节数和文件总大小, 0 表示只能从头下
        resume_at = total = 0
        for attempt in range(attempts):
            url = urls[attempt % len(urls)]
            try:
                async with self.client.get(
                    _request_url(url),
                    headers=_resume_headers(headers, resume_at),
                    allow_redirects=True,
                    proxy=proxy,
                ) as response:
                    if response.status >= 400:
                        if response.status == 416:
                            resume_at = 0
                        raise ClientError(f"HTTP {response.status} {response.reason}")
                    if resume_at and not _can_resume(response, resume_at, total):
                        # 不支持续传的服务器会从头返回整个文件, 其余情况下次重新下
                        resume_at = 0
                        if response.status != 200:
                            raise ClientError("续传内容与已下载部分对不上")
                    # 风控/验证页会以 200 + HTML 返回, 别把它当成媒体存下来
                    if (
                        response.content_type == "text/html"
                        and file_path.suffix.lower() in MEDIA_SUFFIXES
                    ):
                        raise ClientError("服务器返回了网页而不是媒体文件")
                    content_length = response.content_length

                    if content_length == 0:
                        raise ZeroSizeException
                    total = resume_at + content_length if content_length else 0
                    if total > max_bytes:
                        logger.warning(
                            f"媒体大小 {total / 1024 / 1024:.2f} MB 超过 {max_bytes / 1024 / 1024:.0f} MB, 取消下载 | url: {url}"
                        )
                        raise SizeLimitException

                    downloaded = resume_at
                    resumable = total and _supports_range(response)
                    with self.get_progress_bar(file_path.name, total or None) as bar:
                        bar.update(resume_at)
                        mode = "ab" if resume_at else "wb"
                        resume_at = 0
                        async with aiofiles.open(part_path, mode) as file:
                            async for chunk in response.content.iter_chunked(
                                1024 * 1024
                            ):
                                downloaded += len(chunk)
                                if downloaded > max_bytes:
                                    raise SizeLimitException
                                await file.write(chunk)
                                bar.update(len(chunk))
                                if resumable:
                                    resume_at = downloaded

                    if downloaded == 0:
                        raise ZeroSizeException
                    if total and downloaded < total:
                        raise ClientPayloadError(f"数据不完整 {downloaded}/{total}")

                await to_thread(part_path.replace, file_path)
                return file_path
            except CancelledError:
                await safe_unlink(part_path)
                raise
            except (ZeroSizeException, SizeLimitException) as exc:
                await safe_unlink(part_path)
                if isinstance(exc, ZeroSizeException):
                    logger.warning(f"{exc.message} | url: {url}")
                raise
            except (ClientError, TimeoutError, OSError) as exc:
                reason = describe_error(exc)
                if not resume_at or attempt == attempts - 1:
                    await safe_unlink(part_path)
                if attempt < attempts - 1:
                    resume_tip = (
                        f", 从 {resume_at / 1024 / 1024:.1f} MB 处续传"
                        if resume_at
                        else ""
                    )
                    logger.warning(
                        f"下载失败: {reason}, 准备第 {attempt + 1} 次重试{resume_tip} | url: {url}"
                    )
                    await sleep(1 + attempt)
                    continue
                logger.error(f"下载失败: {reason}, 已放弃 | url: {url}")
                raise DownloadException(f"媒体下载失败: {reason}") from exc
        raise DownloadException("媒体下载失败")

    @staticmethod
    def get_progress_bar(desc: str, total: int | None = None) -> tqdm:
        """获取进度条 bar

        Args:
            desc (str): 描述
            total (int | None): 总大小. Defaults to None.

        Returns:
            tqdm: 进度条
        """
        return tqdm(
            total=total,
            unit="B",
            unit_scale=True,
            unit_divisor=1024,
            dynamic_ncols=True,
            colour="green",
            desc=desc,
        )

    @auto_task
    async def download_video(
        self,
        url: str,
        *,
        video_name: str | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        backup_urls: Sequence[str] = (),
    ) -> Path:
        if video_name is None:
            video_name = generate_file_name(url, ".mp4")
        return await self.streamd(
            url,
            file_name=video_name,
            headers=headers,
            proxy=proxy,
            backup_urls=backup_urls,
        )

    @auto_task
    async def download_audio(
        self,
        url: str,
        *,
        audio_name: str | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        backup_urls: Sequence[str] = (),
    ) -> Path:
        if audio_name is None:
            audio_name = generate_file_name(url, ".mp3")
        return await self.streamd(
            url,
            file_name=audio_name,
            headers=headers,
            proxy=proxy,
            backup_urls=backup_urls,
        )

    @auto_task
    async def download_file(
        self,
        url: str,
        *,
        file_name: str | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> Path:
        if file_name is None:
            file_name = generate_file_name(url, ".zip")
        return await self.streamd(
            url, file_name=file_name, headers=headers, proxy=proxy
        )

    @auto_task
    async def download_img(
        self,
        url: str,
        *,
        img_name: str | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        backup_urls: Sequence[str] = (),
    ) -> Path:
        if img_name is None:
            img_name = generate_file_name(url, ".jpg")
        return await self.streamd(
            url,
            file_name=img_name,
            headers=headers,
            proxy=proxy,
            backup_urls=backup_urls,
        )

    @auto_task
    async def video_frame(self, video: Task[Path]) -> Path:
        """从下载好的视频里截一帧当封面, 给平台没提供封面的视频用"""
        # 视频同时是要发送的正文, 这里被取消时不能连带取消下载
        path = await shield(video)
        frame = path.with_name(f"{path.stem}_frame.jpg")
        if frame.exists():
            return frame
        temp = frame.with_name(f"{frame.stem}_{uuid4().hex[:8]}.tmp.jpg")
        try:
            # thumbnail 会在开头约 100 帧里挑有代表性的一帧, 避开黑屏
            await exec_ffmpeg_cmd(
                [
                    *("ffmpeg", "-y", "-v", "error", "-i", str(path)),
                    *("-vf", "thumbnail", "-frames:v", "1", str(temp)),
                ]
            )
            await to_thread(temp.replace, frame)
        except (RuntimeError, OSError) as e:
            await safe_unlink(temp)
            raise DownloadException("视频封面截取失败") from e
        return frame

    async def download_imgs_without_raise(
        self,
        urls: list[str],
        *,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> list[Path]:
        paths_or_errs = await gather(
            *[self.download_img(url, headers=headers, proxy=proxy) for url in urls],
            return_exceptions=True,
        )
        return [p for p in paths_or_errs if isinstance(p, Path)]

    @auto_task
    async def download_av_and_merge(
        self,
        v_url: str,
        a_url: str,
        *,
        output_path: Path,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        v_backup_urls: Sequence[str] = (),
        a_backup_urls: Sequence[str] = (),
    ) -> Path:
        """
        download video and audio file by url with stream and merge

        Args:
            v_backup_urls: 视频流的备用直链
            a_backup_urls: 音频流的备用直链
        """
        v_path, a_path = await gather(
            self.download_video(
                v_url, headers=headers, proxy=proxy, backup_urls=v_backup_urls
            ),
            self.download_audio(
                a_url, headers=headers, proxy=proxy, backup_urls=a_backup_urls
            ),
        )
        await merge_av(v_path=v_path, a_path=a_path, output_path=output_path)
        return output_path

    async def ytdlp_extract_info(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> VideoInfo:
        if (info := self.info_cache.get(url)) is not None:
            return info
        opts = {
            "quiet": True,
            "skip_download": True,
        }
        # 不传请求头时交给 yt-dlp 自己挑, 油管对老旧 UA 会返回残缺的页面数据
        if headers:
            opts["http_headers"] = headers
        if proxy:
            opts["proxy"] = proxy
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if format:
            opts["format"] = format
        # 带油管 Cookie 时 yt-dlp 会改用要解 JS 挑战的客户端, 取信息这步也得有运行时
        if node:
            opts["js_runtimes"] = {"node": {}}
        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore
            raw = await to_thread(ydl.extract_info, url, download=False)
            if not raw:
                raise ParseException("获取视频信息失败")
        info = convert(raw, VideoInfo)
        self.info_cache[url] = info
        return info

    async def ytdlp_extract_raw(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        format: str | None = None,
    ) -> dict[str, Any]:
        opts = {
            "quiet": True,
            "skip_download": True,
        }
        if headers:
            opts["http_headers"] = headers
        if proxy:
            opts["proxy"] = proxy
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if format:
            opts["format"] = format

        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore
            raw = await to_thread(ydl.extract_info, url, download=False)
            if not isinstance(raw, dict):
                raise ParseException("yt-dlp 返回数据异常")
            return raw  # type: ignore

    @auto_task
    async def ytdlp_download_video(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> Path:
        info = await self.ytdlp_extract_info(
            url, cookiefile=cookiefile, headers=headers, proxy=proxy, node=node
        )
        if info.duration > self.cfg.max_duration:
            logger.warning(
                f"媒体时长 {info.duration}s 超过 {self.cfg.max_duration}s, 取消下载 | url: {url}"
            )
            raise DurationLimitException

        video_path = self.cfg.cache_dir / f"{info.file_stem(url)}.mp4"
        if video_path.exists():
            return video_path

        opts = {
            "outtmpl": str(video_path),
            "merge_output_format": "mp4",
            # "format": f"bv[filesize<={info.duration // 10 + 10}M]+ba/b[filesize<={info.duration // 8 + 10}M]",
            # "format": "bv*[height<=720]+ba/b[height<=720]",
            "format": format or "best",
            "postprocessors": [
                {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
            ],
        }
        if headers:
            opts["http_headers"] = headers
        if proxy:
            opts["proxy"] = proxy
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if node:
            opts["js_runtimes"] = {"node": {}}

        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore
            await self._ytdlp_download(ydl, url)
        return video_path

    @staticmethod
    async def _ytdlp_download(ydl: yt_dlp.YoutubeDL, url: str) -> None:
        try:
            await to_thread(ydl.download, [url])
        except yt_dlp.utils.DownloadError as exc:
            reason = describe_error(exc)
            logger.error(f"yt-dlp 下载失败: {reason} | url: {url}")
            raise DownloadException(f"媒体下载失败: {reason}") from exc

    @auto_task
    async def ytdlp_download_video_relaxed(
        self,
        url: str,
        *,
        cookiefile: Path | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        format: str | None = None,
        node: bool = False,
        file_stem: str | None = None,
        format_sort: list[str] | None = None,
        duration: float = 0,
    ) -> Path:
        """不先取信息直接下载, 适合 m3u8 直链

        Args:
            format_sort: 画质偏好, 如 ["res:720"] 表示短边不超过 720 里最清晰的
            duration: 调用方已知的时长 (秒), 超过上限时不下载
        """
        if duration > self.cfg.max_duration:
            logger.warning(
                f"媒体时长 {duration}s 超过 {self.cfg.max_duration}s, 取消下载 | url: {url}"
            )
            raise DurationLimitException
        file_stem = file_stem or generate_file_name(url)
        video_path = self.cfg.cache_dir / f"{file_stem}.mp4"
        if video_path.exists():
            return video_path

        opts = {
            "outtmpl": str(self.cfg.cache_dir / file_stem) + ".%(ext)s",
            "merge_output_format": "mp4",
            "format": format or None,
            "postprocessors": [
                {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
            ],
            "quiet": True,
            "no_warnings": True,
        }
        if not opts["format"]:
            opts.pop("format")
        if format_sort:
            opts["format_sort"] = format_sort
        if headers:
            opts["http_headers"] = headers
        if proxy:
            opts["proxy"] = proxy
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if node:
            opts["js_runtimes"] = {"node": {}}

        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore
            await self._ytdlp_download(ydl, url)
        if video_path.exists():
            return video_path

        # 只认 yt-dlp 给同一 stem 加的格式后缀 (stem.f137.mp4), 免得 id 前缀相同的文件串台
        candidates = sorted(self.cfg.cache_dir.glob(f"{file_stem}.*.mp4"))
        if candidates:
            return candidates[0]
        logger.error(f"yt-dlp 下载后未找到输出文件 | url: {url}")
        raise DownloadException("媒体下载失败: yt-dlp 未产出文件")

    @auto_task
    async def ytdlp_download_audio(
        self,
        url: str,
        *,
        cookiefile: Path | None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
        format: str | None = None,
        node: bool = False,
    ) -> Path:
        info = await self.ytdlp_extract_info(
            url, cookiefile=cookiefile, headers=headers, proxy=proxy, node=node
        )
        file_name = info.file_stem(url)
        audio_path = self.cfg.cache_dir / f"{file_name}.flac"
        if audio_path.exists():
            return audio_path

        opts = {
            "outtmpl": str(self.cfg.cache_dir / file_name) + ".%(ext)s",
            "format": format or "bestaudio/best",
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "flac",
                    "preferredquality": "0",
                }
            ],
            "cookiefile": None,
        }
        if headers:
            opts["http_headers"] = headers
        if proxy:
            opts["proxy"] = proxy
        if cookiefile and cookiefile.is_file():
            opts["cookiefile"] = str(cookiefile)
        if node:
            opts["js_runtimes"] = {"node": {}}

        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore
            await self._ytdlp_download(ydl, url)
        return audio_path
