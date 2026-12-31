"""Steam 商店页: 游戏信息、截图和预告片"""

from __future__ import annotations

import re
from html import unescape
from typing import Any, ClassVar

from aiohttp import ClientConnectionError
from astrbot.api import logger

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..data import Platform
from ..download import Downloader
from ..exception import ParseException
from ._post import Part, Picture, build_post, request_json
from .base import BaseParser, handle
from .comments import steam as steam_comments

DETAIL_API = "https://store.steampowered.com/api/appdetails/"
MAX_SCREENSHOTS = 4
ADULT_ONLY = 3
"""内容描述编号: 仅限成人的性内容"""


class SteamParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name="steam", display_name="Steam")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.steam
        self.comment_service = CommentCardService(self)

    @handle(
        "store.steampowered.com/app/", r"store\.steampowered\.com/app/(?P<appid>\d+)"
    )
    async def _parse(self, searched: re.Match[str]):
        appid = searched.group("appid")
        app, region_locked = await self._details(appid)
        try:
            rating = steam_comments.rating(await steam_comments.query(self, appid, 1))
        except Exception as e:  # noqa: BLE001 - 好评率只是附加信息
            logger.debug(f"[Steam] 好评率读取失败: {e!r}")
            rating = ""

        developers = [str(d) for d in app.get("developers") or []]
        parts = self._parts(app, appid, rating, region_locked)
        result = build_post(
            self,
            title=str(app.get("name") or appid),
            url=f"https://store.steampowered.com/app/{appid}/",
            parts=parts,
            author="、".join(developers),
        )
        return self.comment_service.attach(
            result,
            appid,
            lambda: steam_comments.fetch(self, appid),
            stats=[
                ("like", "好评率", rating.partition("（")[0]),
                (
                    "reply",
                    "评测",
                    (app.get("recommendations") or {}).get("total"),
                ),
                ("coin", "价格", self._price(app).partition("（")[0]),
            ],
        )

    async def _details(self, appid: str) -> tuple[dict, bool]:
        """返回 (游戏信息, 是否国区不可见)"""
        for region in ("cn", "us"):
            try:
                payload = await request_json(
                    self,
                    DETAIL_API,
                    params={"appids": appid, "l": "schinese", "cc": region},
                )
            except (ClientConnectionError, TimeoutError) as e:
                raise ParseException("连不上 Steam 商店，请检查代理设置") from e
            entry = payload.get(appid) or {}
            if entry.get("success") and entry.get("data"):
                return entry["data"], region != "cn"
        raise ParseException("游戏不存在或已从商店下架")

    def _parts(
        self, app: dict[str, Any], appid: str, rating: str, region_locked: bool
    ) -> list[Part]:
        release = app.get("release_date") or {}
        publishers = [str(p) for p in app.get("publishers") or []]
        if publishers == app.get("developers"):
            publishers = []
        facts = [
            ("价格", self._price(app)),
            ("好评率", rating),
            ("类型", " / ".join(g["description"] for g in app.get("genres") or [])),
            ("发行日期", release.get("date")),
            ("发行商", "、".join(publishers)),
        ]
        lines = [f"{name}：{value}" for name, value in facts if value]
        if region_locked:
            lines.append("（国区商店不可见，价格为美区）")
        text = f"{unescape(app.get('short_description') or '')}\n\n" + "\n".join(lines)

        descriptors = (app.get("content_descriptors") or {}).get("ids") or []
        if ADULT_ONLY in descriptors:
            return [f"{text}\n\n（成人内容，图片和预告片已忽略）"]

        parts: list[Part] = []
        if header := app.get("header_image"):
            parts.append(Picture(header))
        parts.append(text)
        parts.extend(
            Picture(shot["path_full"])
            for shot in (app.get("screenshots") or [])[:MAX_SCREENSHOTS]
            if shot.get("path_full")
        )
        movie = next((m for m in app.get("movies") or [] if m.get("hls_h264")), None)
        if movie:
            parts.append(
                self.create_video_content_by_task(
                    # 清单里音画分离, 由 yt-dlp 调用 FFmpeg 合并
                    self.downloader.ytdlp_download_video_relaxed(
                        movie["hls_h264"],
                        headers=self.headers,
                        proxy=self.proxy,
                        format="bv*+ba/b",
                        format_sort=["res:720", "vcodec:h264"],
                        file_stem=f"steam_{appid}_{movie.get('id')}",
                    ),
                    movie.get("thumbnail"),
                )
            )
        return parts

    @staticmethod
    def _price(app: dict[str, Any]) -> str:
        if app.get("is_free"):
            return "免费"
        price = app.get("price_overview") or {}
        final = str(price.get("final_formatted") or "")
        if discount := price.get("discount_percent"):
            return f"{final}（-{discount}%，原价 {price.get('initial_formatted')}）"
        if not final and (app.get("release_date") or {}).get("coming_soon"):
            return "尚未发售"
        return final
