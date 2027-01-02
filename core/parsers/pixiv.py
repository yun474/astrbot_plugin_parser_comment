"""Pixiv 插画、漫画、动图和小说, 只处理全年龄作品

接口参考 fllesser/nonebot-plugin-parser 的早期 MIT 版本。
"""

from __future__ import annotations

import asyncio
import re
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar

from PIL import Image

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..cookie import CookieJar
from ..data import ImageContent, Platform
from ..download import Downloader
from ..exception import DownloadException, ParseException
from ..translate import translate
from ..work_card import Stat
from ._post import Part, Picture, build_post, request_json, split_article
from .base import BaseParser, handle
from .comments import pixiv as pixiv_comments

AJAX = "https://www.pixiv.net/ajax"
UGOIRA = 2
MAX_PAGES = 30
ORIGINAL_PAGES = 4
"""不超过这个页数时发原图, 更多页改用 1200 像素的大图"""
GIF_PIXELS = 30_000_000
"""动图所有帧的像素总和上限, 超出时等比缩小, 避免成品过大"""


class PixivParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name="pixiv", display_name="Pixiv")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.pixiv
        # 图床校验 Referer, 不带会返回 403
        self.headers.update({"Referer": "https://www.pixiv.net/"})
        # Cookie 只发给接口, 不发给图床
        self.api_headers = self.headers.copy()
        self.cookiejar = CookieJar(config, self.mycfg, domain="pixiv.net")
        if self.cookiejar.cookies_str:
            self.api_headers["cookie"] = self.cookiejar.cookies_str
        self.comment_service = CommentCardService(self)

    async def ajax(self, path: str, **params) -> Any:
        payload = await request_json(
            self,
            f"{AJAX}/{path}",
            params=params,
            headers=self.api_headers,
        )
        if payload.get("error"):
            raise ParseException(payload.get("message") or "Pixiv 返回错误")
        return payload.get("body") or {}

    async def _work(self, path: str) -> dict:
        try:
            work = await self.ajax(path)
        except ParseException as e:
            raise ParseException("作品不存在、已删除或需要登录才能查看") from e
        # 分级缺失或无法识别时同样不下载
        if work.get("xRestrict") != 0:
            raise ParseException("R18 内容已忽略")
        return work

    @handle("pixiv.net/", r"pixiv\.net/(?:[a-z]{2}/)?artworks/(?P<pid>\d+)")
    @handle("pid", r"^\s*pid\s*[:：]?\s*(?P<pid>\d{5,})\s*$")
    @handle("PID", r"^\s*PID\s*[:：]?\s*(?P<pid>\d{5,})\s*$")
    async def _parse_artwork(self, searched: re.Match[str]):
        pid = searched.group("pid")
        work = await self._work(f"illust/{pid}")
        parts = await self._intro(work)
        if work.get("illustType") == UGOIRA:
            parts.insert(0, await self._ugoira(pid))
        else:
            pages = await self.ajax(f"illust/{pid}/pages")
            parts = [*self._pictures(pages), *parts]
        result = build_post(
            self,
            title=str(work.get("title") or ""),
            url=f"https://www.pixiv.net/artworks/{pid}",
            parts=parts,
            author=str(work.get("userName") or ""),
            timestamp=_timestamp(work.get("createDate")),
            max_images=MAX_PAGES,
        )
        return self.comment_service.attach(
            result,
            pid,
            lambda: pixiv_comments.fetch(
                self, "illust", pid, int(work.get("commentCount") or 0)
            ),
            stats=_stats(work),
        )

    @handle("pixiv.net/novel/", r"pixiv\.net/novel/show\.php\?(?:\S*&)?id=(?P<nid>\d+)")
    async def _parse_novel(self, searched: re.Match[str]):
        nid = searched.group("nid")
        work = await self._work(f"novel/{nid}")
        parts = await self._intro(work)
        if cover := work.get("coverUrl"):
            parts.insert(0, Picture(cover))
        parts.append(clean_novel(str(work.get("content") or "")))
        result = build_post(
            self,
            title=str(work.get("title") or ""),
            url=f"https://www.pixiv.net/novel/show.php?id={nid}",
            parts=parts,
            author=str(work.get("userName") or ""),
            timestamp=_timestamp(work.get("createDate")),
        )
        return self.comment_service.attach(
            result,
            f"novel_{nid}",
            lambda: pixiv_comments.fetch(
                self, "novel", nid, int(work.get("commentCount") or 0)
            ),
            stats=_stats(work),
        )

    async def _intro(self, work: dict) -> list[Part]:
        """简介、标签和译文"""
        title = str(work.get("title") or "")
        description = "\n".join(
            p
            for p in split_article(str(work.get("description") or ""))
            if isinstance(p, str)
        )
        tags = [
            f"#{tag['tag']}" + _tag_translation(tag)
            for tag in (work.get("tags") or {}).get("tags") or []
        ]
        translated = [t for t in await translate([title, description], self.mycfg) if t]
        parts: list[Part] = [description, " ".join(tags)]
        if translated:
            parts.append("【译文】\n" + "\n".join(translated))
        return [p for p in parts if p]

    @staticmethod
    def _pictures(pages: list[dict]) -> list[Part]:
        pictures: list[Part] = []
        for page in pages:
            urls = page.get("urls") or {}
            original, regular = urls.get("original"), urls.get("regular")
            order = (
                (original, regular)
                if len(pages) <= ORIGINAL_PAGES
                else (regular, original)
            )
            found = [url for url in order if url]
            if found:
                pictures.append(Picture(found[0], tuple(found[1:])))
        return pictures

    async def _ugoira(self, pid: str) -> Part:
        meta = await self.ajax(f"illust/{pid}/ugoira_meta")
        if not meta.get("src") or not meta.get("frames"):
            raise ParseException("动图数据不完整")
        task = asyncio.create_task(self._build_gif(pid, meta), name=f"pixiv_{pid}_gif")
        # 发送前就被取消时没人取异常, 避免 asyncio 刷屏
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return ImageContent(task)

    async def _build_gif(self, pid: str, meta: dict) -> Path:
        target = self.cfg.cache_dir / f"pixiv_{pid}.gif"
        if target.exists():
            return target
        archive = await self.downloader.download_file(
            meta["src"],
            headers=self.headers,
            proxy=self.proxy,
            file_name=f"pixiv_{pid}_ugoira.zip",
        )
        try:
            return await asyncio.to_thread(make_gif, archive, meta["frames"], target)
        except (OSError, KeyError, zipfile.BadZipFile) as e:
            raise DownloadException("动图合成失败") from e


def make_gif(archive: Path, frames: list[dict], target: Path) -> Path:
    images: list[Image.Image] = []
    scale = None
    with zipfile.ZipFile(archive) as pack:
        for frame in frames:
            with Image.open(BytesIO(pack.read(frame["file"]))) as raw:
                image = raw.convert("RGB")
            if scale is None:
                total = image.width * image.height * len(frames)
                scale = min(1.0, (GIF_PIXELS / total) ** 0.5)
            if scale < 1:
                size = (round(image.width * scale), round(image.height * scale))
                image = image.resize(size, Image.Resampling.LANCZOS)
            images.append(image.quantize(256))
    # 先写临时文件再改名, 缓存目录里只留完整的成品
    temp = target.with_name(f"{target.name}.part")
    images[0].save(
        temp,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=[max(20, int(f.get("delay") or 0)) for f in frames],
        loop=0,
    )
    temp.replace(target)
    return target


def clean_novel(text: str) -> str:
    """去掉小说正文里的排版标记, 保留注音和链接文字"""
    text = re.sub(r"\[\[rb:(.+?)\s*>\s*(.+?)\]\]", r"\1（\2）", text)
    text = re.sub(r"\[\[jumpuri:(.+?)\s*>\s*(.+?)\]\]", r"\1（\2）", text)
    text = re.sub(r"\[chapter:(.*?)\]", r"\n\1\n", text)
    text = text.replace("[newpage]", "\n\n")
    text = re.sub(r"\[(?:uploadedimage|pixivimage):[^\]]*\]", "［插图］", text)
    text = re.sub(r"\[jump:\d+\]", "", text)
    return re.sub(r"\n{3,}", "\n\n", text.replace("\r\n", "\n")).strip()


def _tag_translation(tag: dict) -> str:
    translation = (tag.get("translation") or {}).get("en")
    return f"（{translation}）" if translation else ""


def _stats(work: dict) -> list[Stat]:
    return [
        ("view", "浏览", work.get("viewCount")),
        ("like", "点赞", work.get("likeCount")),
        ("favorite", "收藏", work.get("bookmarkCount")),
        ("reply", "评论", work.get("commentCount")),
    ]


def _timestamp(value: Any) -> int | None:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp())
    except ValueError:
        return None
