"""通过抖音网页的签名请求读取评论，异步生成独立评论卡片。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from astrbot.api import logger

from ...comment_card import MAX_REPLIES, CommentCardService, make_comment
from ...data import DynamicContent, ImageContent, SendGroup
from ...work_card import build_work


class DouyinCommentService(CommentCardService):
    API_PATH = "/aweme/v1/web/comment/list/"
    MAX_PAGES = 3
    # 使用网页已经生成的设备参数；fetch 必须传字符串，才能经过网站 SDK 签名。
    FETCH_PAGE = """async ({original, cursor}) => {
        const url = new URL(original);
        url.searchParams.delete('a_bogus');
        url.searchParams.delete('X-Bogus');
        url.searchParams.set('cursor', String(cursor));
        url.searchParams.set('count', '20');
        const response = await fetch(url.toString(), {
            credentials: 'include', signal: AbortSignal.timeout(8000)
        });
        if (!response.ok) throw new Error(`评论接口 HTTP ${response.status}`);
        return await response.json();
    }"""

    def __init__(self, parser):
        super().__init__(parser)
        self.merge = bool(parser.mycfg.comment_merge_with_video)
        self._lock = asyncio.Semaphore(2)

    @property
    def asset_headers(self) -> dict[str, str]:
        return {"Referer": "https://www.douyin.com/"}

    def build_send_groups(
        self,
        contents,
        vid: str,
        title: str,
        author: str,
        *,
        kind: str = "video",
        cover: str | Path | asyncio.Task | None = None,
        **work,
    ):
        """
        Args:
            work: 封面下方的作者和数据, 见 build_work
        """
        preserve_order = any(isinstance(c, DynamicContent) for c in contents)
        if not self.enabled or not self.limit:
            return (
                [SendGroup(contents=contents, preserve_order=True)]
                if preserve_order
                else []
            )

        async def fetch():
            async with self._lock:
                return await self._fetch_comments(vid, kind=kind)

        task = self.start(
            vid,
            title=title,
            author=author,
            cover=cover,
            fetch=fetch,
            work=build_work(self.parser, contents, **work),
        )
        comments = [ImageContent(task, standalone=True)]
        if self.merge:
            return [
                SendGroup(
                    contents=[*contents, *comments],
                    force_merge=True,
                    preserve_order=True,
                )
            ]
        return [
            SendGroup(contents=contents, preserve_order=preserve_order),
            SendGroup(contents=comments, force_merge=True, render_card=False),
        ]

    @classmethod
    def _matches_response(cls, response, vid: str) -> bool:
        url = urlparse(response.url)
        return (
            (url.hostname or "").endswith(".douyin.com")
            and url.path == cls.API_PATH
            and parse_qs(url.query).get("aweme_id") == [vid]
        )

    @staticmethod
    def _validate_page(payload: dict) -> list[dict]:
        if not isinstance(payload, dict) or payload.get("status_code") != 0:
            raise ValueError("评论接口返回失败，可能需要更新抖音 Cookies")
        comments = payload.get("comments")
        if comments is None and payload.get("total") == 0:
            return []
        if not isinstance(comments, list):
            raise TypeError("评论接口未返回评论列表")
        return comments

    async def _fetch_comments(
        self, vid: str, *, kind: str = "video"
    ) -> tuple[list[dict], int]:
        # 浏览器由共享 HTML 渲染器统一管理（空闲自动退出），每次读取用独立 context 隔离 Cookie。
        options = {"locale": "zh-CN"}
        if self.parser.proxy:
            options["proxy"] = {"server": self.parser.proxy}
        async with self.parser.html_renderer.browser_context(**options) as context:
            cookies = [
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain,
                    "path": c.path,
                    "secure": c.secure,
                }
                for c in self.parser.cookiejar.cookies
                if not c.is_expired()
                and c.domain.lstrip(".") in ("douyin.com", "www.douyin.com")
            ]
            if cookies:
                await context.add_cookies(cookies)
            page = await context.new_page()

            # 阻止后台视频下载；图文页需加载图片后才会触发评论请求。
            async def route_request(route):
                if route.request.resource_type == "media":
                    await route.abort()
                else:
                    await route.continue_()

            await page.route("**/*", route_request)
            async with asyncio.timeout(35):
                async with page.expect_response(
                    lambda r: self._matches_response(r, vid), timeout=25000
                ) as event:
                    await page.goto(
                        f"https://www.douyin.com/{kind}/{vid}",
                        wait_until="domcontentloaded",
                        timeout=25000,
                    )
                response = await event.value
                # 图文页可能已内嵌首屏，首次网络请求从后续页开始；回到第 0 页取热评。
                if parse_qs(urlparse(response.url).query).get("cursor", ["0"]) != ["0"]:
                    payload = await page.evaluate(
                        self.FETCH_PAGE, {"original": response.url, "cursor": 0}
                    )
                else:
                    payload = await response.json()
                result = []
                seen = set()
                cursors = set()
                total = 0
                for page_no in range(self.MAX_PAGES):
                    items = self._validate_page(payload)
                    total = int(payload.get("total") or total)
                    for item in items:
                        comment = self._parse_comment(item)
                        if comment and comment["id"] not in seen:
                            seen.add(comment["id"])
                            result.append(comment)
                    if (
                        len(result) >= self.limit
                        or not payload.get("has_more")
                        or not items
                        or page_no + 1 == self.MAX_PAGES
                    ):
                        break
                    cursor = payload.get("cursor")
                    if cursor is None or cursor in cursors:
                        break
                    cursors.add(cursor)
                    try:
                        payload = await page.evaluate(
                            self.FETCH_PAGE,
                            {"original": response.url, "cursor": cursor},
                        )
                        self._validate_page(payload)
                    except Exception as e:  # noqa: BLE001 - 后续页失败仍可展示已有评论
                        logger.debug(
                            f"[抖音评论] 后续页不可用，保留已获取的评论: {type(e).__name__}"
                        )
                        break
                return result[: self.limit], total

    @staticmethod
    def _image_url(image) -> str:
        if not isinstance(image, dict):
            return ""
        for url in image.get("url_list") or []:
            if isinstance(url, str) and url.startswith(("https://", "http://")):
                return url
        return ""

    def _parse_comment(self, item: dict, *, nested=False) -> dict | None:
        if not isinstance(item, dict) or not item.get("cid"):
            return None
        pictures = [
            url
            for image in (item.get("image_list") or [])[:9]
            if (url := self._image_url(image.get("origin_url") or image))
        ]
        if emoji := self._image_url((item.get("sticker") or {}).get("static_url")):
            pictures.append(emoji)
        user = item.get("user") or {}
        replies = []
        if self.show_replies and not nested:
            replies = [
                reply
                for raw in (item.get("reply_comment") or [])[:MAX_REPLIES]
                if (reply := self._parse_comment(raw, nested=True))
            ]
        return make_comment(
            item["cid"],
            user.get("nickname") or "抖音用户",
            item.get("text"),
            avatar=self._image_url(user.get("avatar_thumb")),
            pictures=pictures,
            likes=item.get("digg_count"),
            time=item.get("create_time"),
            location=item.get("ip_label"),
            author=item.get("label_text") == "作者",
            liked=item.get("is_author_digged"),
            pinned=item.get("stick_position"),
            reply_count=item.get("reply_comment_total"),
            replies=replies,
        )
