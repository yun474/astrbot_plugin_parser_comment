"""各平台共用的评论区卡片: 顶部放作品大封面、作者和互动数据, 下面是热门评论

平台只需要提供取评论的函数, 返回 (评论列表, 评论总数)。评论用 make_comment() 构造。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import monotonic

from astrbot.api import logger

from .comment_utils import CommentImageCache, download_comment_assets, draft_path
from .data import GraphicsContent, ImageContent, SendGroup, VideoContent
from .exception import DownloadLimitException
from .html_render import image_data_uri
from .translate import Native, translate
from .utils import stable_url
from .work_card import COVER_TIMEOUT, Stat, build_work, load_picture

Comments = tuple[list[dict], int]

MAX_TEXT = 500
MAX_LINES = 12
MAX_REPLIES = 3
MAX_PICTURES = 9


@dataclass(frozen=True, slots=True)
class CardStyle:
    """卡片里随平台变化的部分"""

    brand: str
    """主题色"""
    brand_soft: str
    """浅色底, 用在「作者」标签上"""
    author_tag: str = "作者"
    """发帖人在评论区的称呼"""
    heart: bool = False
    """点赞图标用爱心还是大拇指"""
    footer: str = ""
    """页脚品牌字样, 留空用平台显示名"""


STYLES = {
    "douyin": CardStyle("#FE2C55", "#FFF0F3", heart=True),
    "weibo": CardStyle("#FF8200", "#FFF4E5", "博主"),
    "kuaishou": CardStyle("#FF4906", "#FFF0EA", heart=True),
    "xiaoheihe": CardStyle("#14191E", "#EEF0F2", "楼主"),
    "zhihu": CardStyle("#056DE8", "#EAF3FF"),
    "acfun": CardStyle("#FD4C5D", "#FFEFF1", "UP", footer="AcFun"),
    "nga": CardStyle("#A0672B", "#FAF1E3", "楼主"),
    "twitter": CardStyle("#1D9BF0", "#E8F5FD", heart=True, footer="X"),
    "youtube": CardStyle("#FF0033", "#FFECEF", footer="YouTube"),
    "miyoushe": CardStyle("#3A7BD5", "#EAF2FC", "楼主"),
    "taptap": CardStyle("#00B8A9", "#E5F8F6", "楼主"),
    "steam": CardStyle("#1B2838", "#E8EDF2"),
    "pixiv": CardStyle("#0096FA", "#E5F4FF", heart=True),
    "lofter": CardStyle("#2E8B7A", "#E8F4F1", heart=True, footer="LOFTER"),
}


def make_comment(
    cid,
    name: str,
    message: str,
    *,
    avatar: str = "",
    pictures: list[str] | None = None,
    likes=0,
    time=0,
    time_text: str = "",
    location: str = "",
    author: bool = False,
    liked: bool = False,
    pinned: bool = False,
    reply_count=0,
    replies: list[dict] | None = None,
    emotes: dict[str, str] | None = None,
) -> dict | None:
    """构造一条评论, 没有文字也没有图片时返回 None

    Args:
        emotes: 正文里的表情代码到图片链接的映射, 如 {"[doge]": "https://..."}
        time: 秒级时间戳
        time_text: 平台只给「3年前」这样的文字时用它代替 time
    """
    # 空行压成换行, 刷屏的竖排文字只留前几行, 避免把卡片撑得很长
    lines = [line for line in str(message or "").splitlines() if line.strip()]
    message = "\n".join(lines[:MAX_LINES]).strip()
    pictures = [url for url in pictures or [] if url][:MAX_PICTURES]
    if not message and not pictures:
        return None
    if len(lines) > MAX_LINES:
        message += "…"
    if len(message) > MAX_TEXT:
        message = message[:MAX_TEXT] + "…"
    return {
        "id": str(cid),
        "name": str(name or "匿名用户"),
        "message": message,
        "avatar_url": avatar or "",
        "picture_urls": pictures,
        "emotes": {k: v for k, v in (emotes or {}).items() if v and k in message},
        "likes": int(likes or 0),
        "time": int(time or 0),
        "time_text": str(time_text or ""),
        "location": str(location or ""),
        "author": bool(author),
        "liked": bool(liked),
        "pinned": bool(pinned),
        "reply_count": int(reply_count or 0),
        "replies": (replies or [])[:MAX_REPLIES],
    }


def pick_cover(contents) -> Path | asyncio.Task | None:
    """从作品媒体里挑一张当封面"""
    for cont in contents:
        if isinstance(cont, VideoContent) and cont.cover is not None:
            return cont.cover
        if isinstance(cont, (ImageContent, GraphicsContent)):
            return cont.path_task
    return None


class CommentCardService:
    """取评论、下载配图、渲染成图, 全程在后台任务里完成, 失败只跳过评论区"""

    TEMPLATE = "comments.html"
    CARD_VERSION = 5
    """改动卡片版式时递增, 让旧缓存失效"""
    INLINE_TIMEOUT = 10
    """评论拼进作品卡片时最多等多少秒, 超时就只发作品卡片"""

    def __init__(self, parser, native_translate=None):
        """native_translate: 平台自带的评论翻译, (评论, 目标语言) -> 译文"""
        self.parser = parser
        self.native_translate = native_translate
        self.platform = type(parser).platform
        self.style = STYLES[self.platform.name]
        cfg = parser.mycfg
        self.enabled = cfg.comment_render_enable is not False
        self.limit = max(
            0, min(20, 9 if cfg.comment_limit is None else int(cfg.comment_limit))
        )
        self.show_replies = cfg.comment_show_replies is not False
        self.image_cache = CommentImageCache()

    @property
    def available(self) -> bool:
        return bool(self.enabled and self.limit)

    @property
    def label(self) -> str:
        return f"{self.platform.display_name}评论"

    @property
    def asset_headers(self) -> dict[str, str]:
        """下载头像配图用的请求头, 只带 Referer 不带登录信息"""
        headers = self.parser.headers
        referer = headers.get("referer") or headers.get("Referer")
        return {"Referer": referer} if referer else {}

    def attach(
        self,
        result,
        cid,
        fetch: Callable[[], Awaitable[Comments]],
        *,
        stats: Sequence[Stat] = (),
        title: str = "",
    ):
        """给解析结果附上评论区图片, 返回同一个 result

        Args:
            cid: 作品 ID, 用于缓存
            fetch: 取评论的异步函数
            stats: 作品的播放、点赞等数据
            title: 卡片标题, 留空用作品标题或正文
        """
        if not self.available:
            return result
        contents = [
            *result.contents,
            *(result.repost.contents if result.repost else ()),
        ]
        task = self.start(
            str(cid),
            title=(title or result.title or result.text or "").strip()
            or f"{self.platform.display_name}作品",
            author=result.author.name if result.author else "",
            cover=pick_cover(contents),
            fetch=fetch,
            work=build_work(
                self.parser,
                contents,
                avatar=result.author.avatar if result.author else None,
                timestamp=result.timestamp,
                stats=stats,
            ),
        )
        result.extra_groups.append(
            SendGroup(
                [ImageContent(task, standalone=True)],
                force_merge=True,
                render_card=False,
            )
        )
        return result

    async def inline_context(
        self, fetch: Callable[[], Awaitable[Comments]]
    ) -> dict | None:
        """给自带作品卡片的平台取 comment_list.html 要用的数据, 取不到时返回 None"""
        deadline = monotonic() + self.INLINE_TIMEOUT
        try:
            comments, total = await asyncio.wait_for(fetch(), self.INLINE_TIMEOUT)
            comments = self._trim([c for c in comments if c])
            if not comments:
                return None
            # 取评论已经用掉的时间从配图里扣, 但至少留 3 秒, 否则头像全是空的
            await asyncio.gather(
                self._translate(comments),
                self._attach_assets(comments, max(3, deadline - monotonic())),
            )
        except Exception as e:  # noqa: BLE001 - 没有评论不影响作品卡片
            logger.warning(
                f"[{self.label}] 跳过评论区 ({type(e).__name__}): {str(e)[:200]}"
            )
            return None
        return self._list_context(comments, total)

    def start(self, cid: str, **kwargs) -> asyncio.Task[Path]:
        task = asyncio.create_task(
            self._build(cid, **kwargs), name=f"{self.platform.name}_comments_{cid}"
        )
        # 发送前就被取消时没人取异常, 避免 asyncio 刷屏
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return task

    async def _build(self, cid: str, *, title, author, cover, fetch, work=None) -> Path:
        try:
            return await self.image_cache.get(
                (cid, title, author, self.limit, self.show_replies),
                lambda: self._render(
                    cid, title=title, author=author, cover=cover, fetch=fetch, work=work
                ),
            )
        except DownloadLimitException:
            raise
        except Exception as e:
            logger.warning(
                f"[{self.label}] 跳过评论区 ({type(e).__name__}): {str(e)[:200]}"
            )
            raise DownloadLimitException(f"{self.label}区暂不可用") from e

    async def _render(
        self, cid: str, *, title, author, cover, fetch, work=None
    ) -> Path:
        started = monotonic()
        stage = "获取评论"
        try:
            comments, total = await fetch()
            comments = self._trim([c for c in comments if c])
            if not comments:
                raise DownloadLimitException(f"{self.label}区为空或不可见")
            stage = "翻译"
            await self._translate(comments)
            seed = json.dumps(
                [
                    self.CARD_VERSION,
                    title,
                    author,
                    bool(cover),
                    work and [work["date"], work["duration"], work["stats"]],
                    total,
                    [self._seed_comment(c) for c in comments],
                ],
                ensure_ascii=False,
                sort_keys=True,
            )
            digest = hashlib.sha256(seed.encode()).hexdigest()[:16]
            safe_id = re.sub(r"\W", "_", cid)
            path = (
                self.parser.cfg.cache_dir
                / f"{self.platform.name}_comments_{safe_id}_{digest}.jpg"
            )
            if self.image_cache.is_cached(path):
                return path
            stage = "下载配图"
            cover_uri, avatar, _ = await asyncio.gather(
                self._load_cover(cover),
                load_picture(work and work["avatar"]),
                self._attach_assets(comments),
            )
            if cover and not cover_uri:
                path = draft_path(path)
            if work:
                work = {**work, "avatar": avatar and avatar[0]}
            stage = "截图"
            return await self.parser.html_renderer.render(
                self.TEMPLATE,
                self.build_context(title, author, cover_uri, comments, total, work),
                path,
            )
        finally:
            logger.debug(
                f"[{self.label}] {cid} 结束于{stage}，耗时 {monotonic() - started:.2f}s"
            )

    async def _translate(self, comments: list[dict]) -> None:
        every = [c for root in comments for c in (root, *root["replies"])]
        native: Native | None = None
        if fn := self.native_translate:
            native = lambda i, target: fn(every[i], target)
        translations = await translate(
            [c["message"] for c in every], self.parser.mycfg, native
        )
        for comment, translation in zip(every, translations):
            # 和原文一样不留空行
            comment["translation"] = translation and re.sub(
                r"\n\s*\n", "\n", translation
            )

    def _trim(self, comments: list[dict]) -> list[dict]:
        comments = comments[: self.limit]
        if not self.show_replies:
            for comment in comments:
                comment["replies"] = []
        return comments

    def build_context(self, title, author, cover, comments, total, work=None) -> dict:
        return {
            "width": 720,
            "platform": self.platform.display_name,
            "title": title,
            "author": author,
            "cover": cover and cover[0],
            "cover_tall": bool(cover and cover[1]),
            "work": work,
            **self._list_context(comments, total),
        }

    def _list_context(self, comments: list[dict], total: int) -> dict:
        """comment_list.html 用到的数据"""
        return {
            "style": self.style,
            "footer": self.style.footer or self.platform.display_name,
            "total": total,
            "comments": comments,
            "show_replies": self.show_replies,
        }

    @classmethod
    def _seed_comment(cls, comment: dict) -> dict:
        """图片链接每次都带新的签名参数, 去掉后再参与摘要, 否则缓存永远不命中"""
        return {
            **comment,
            "avatar_url": stable_url(comment["avatar_url"]),
            "picture_urls": [stable_url(u) for u in comment["picture_urls"]],
            "emotes": sorted(comment["emotes"]),
            "replies": [cls._seed_comment(r) for r in comment["replies"]],
        }

    async def _load_cover(self, cover) -> tuple[str, bool] | None:
        """平台给的是链接时先下载, 其余直接等正文的下载任务"""
        return await load_picture(
            self._download(cover) if cover and isinstance(cover, str) else cover,
            COVER_TIMEOUT,
        )

    def _download(self, url: str):
        return self.parser.downloader.download_img(
            url, headers=self.asset_headers, proxy=self.parser.proxy
        )

    async def _attach_assets(self, comments: list[dict], timeout: float = 8) -> None:
        async def download(url):
            path = await self._download(url)
            return await asyncio.to_thread(image_data_uri, path)

        every = [c for root in comments for c in (root, *root["replies"])]
        assets = await download_comment_assets(
            [
                url
                for c in every
                for url in (
                    c["avatar_url"],
                    *c["picture_urls"],
                    *c["emotes"].values(),
                )
            ],
            download,
            timeout=timeout,
        )
        for comment in every:
            comment["avatar"] = assets.get(comment["avatar_url"])
            comment["pictures"] = [
                uri for url in comment["picture_urls"] if (uri := assets.get(url))
            ]
            comment["segments"] = self._split_emotes(
                comment["message"],
                {k: assets.get(url) for k, url in comment["emotes"].items()},
            )
            comment["date"] = (
                datetime.fromtimestamp(
                    comment["time"], self.parser.cfg.timezone
                ).strftime("%Y-%m-%d")
                if comment["time"]
                else comment["time_text"]
            )

    @staticmethod
    def _split_emotes(message: str, emotes: dict[str, str | None]) -> list[dict]:
        """把正文拆成文字和表情图片; 没下载到的表情保留原来的代码"""
        ready = {k: uri for k, uri in emotes.items() if uri}
        if not ready:
            return [{"text": message}]
        pattern = "|".join(re.escape(k) for k in sorted(ready, key=len, reverse=True))
        return [
            {"image": ready[part]} if part in ready else {"text": part}
            for part in re.split(f"({pattern})", message)
            if part
        ]
