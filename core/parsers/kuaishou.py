import re
from random import choice
from typing import ClassVar, TypeAlias

import msgspec
from msgspec import Struct, field

from ..comment_card import CommentCardService
from ..config import PluginConfig
from ..cookie import CookieJar
from ..data import Platform
from ..download import Downloader
from ..live_photo import GalleryItem, build_gallery
from .base import BaseParser, ParseException, handle
from .comments import kuaishou as kuaishou_comments


class KuaiShouParser(BaseParser):
    """快手解析器"""

    # 平台信息
    platform: ClassVar[Platform] = Platform(name="kuaishou", display_name="快手")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.kuaishou
        self.ios_headers.update({"Referer": "https://v.kuaishou.com/"})
        self.cookiejar = CookieJar(config, self.mycfg, domain="kuaishou.com")
        if self.cookiejar.cookies_str:
            self.ios_headers["cookie"] = self.cookiejar.cookies_str
        self.comment_service = CommentCardService(self)

    # https://v.kuaishou.com/2yAnzeZ
    @handle("v.kuaishou", r"v\.kuaishou\.com/[A-Za-z\d._?%&+\-=/#]+")
    # https://www.kuaishou.com/short-video/3xhjgcmir24m4nm
    @handle("kuaishou", r"(?:www\.)?kuaishou\.com/[A-Za-z\d._?%&+\-=/#]+")
    # https://v.m.chenzhongtech.com/fw/photo/3xburnkmj3auazc
    @handle("chenzhongtech", r"(?:v\.m\.)?chenzhongtech\.com/fw/[A-Za-z\d._?%&+\-=/#]+")
    async def _parse_v_kuaishou(self, searched: re.Match[str]):
        # 从匹配对象中获取原始URL
        url = f"https://{searched.group(0)}"
        real_url = await self.get_redirect_url(url, headers=self.ios_headers)

        if len(real_url) <= 0:
            raise ParseException("failed to get location url from url")

        # /fw/long-video/ 返回结果不一样, 统一替换为 /fw/photo/ 请求
        real_url = real_url.replace("/fw/long-video/", "/fw/photo/")

        async with self.session.get(real_url, headers=self.ios_headers) as resp:
            if resp.status >= 400:
                raise ParseException(f"获取页面失败 {resp.status}")
            response_text = await resp.text()

        pattern = r"window\.INIT_STATE\s*=\s*(.*?)</script>"
        matched = re.search(pattern, response_text)

        if not matched:
            raise ParseException("failed to parse video JSON info from HTML")

        json_str = matched.group(1).strip()
        init_state = msgspec.json.decode(json_str, type=KuaishouInitState)
        photo = next(
            (d.photo for d in init_state.values() if d.photo is not None), None
        )
        if photo is None:
            raise ParseException("作品不存在、已删除，或需要登录才能查看")

        url_id = re.search(r"/(?:photo|short-video)/(\w+)", real_url)
        photo_id = photo.photo_id or (url_id[1] if url_id else "")
        contents = []

        # 添加视频内容
        if video_url := photo.video_url:
            # CDN 线路随机挑, 直链每次都不一样, 按作品 ID 命名才能复用缓存
            contents.append(
                self.create_video_content(
                    video_url,
                    photo.cover_url,
                    photo.duration / 1000,
                    headers=self.ios_headers,
                    video_name=f"kuaishou_{photo_id}.mp4" if photo_id else None,
                )
            )

        # 添加图片内容
        if img_urls := photo.img_urls:
            atlas = photo.ext_params.atlas
            contents.extend(
                await build_gallery(
                    self,
                    [GalleryItem(url) for url in img_urls],
                    music_url=atlas.music_url,
                    merge_stills=bool(self.mycfg.gallery_merge_video),
                    headers=self.ios_headers,
                )
            )

        # 构建作者
        author = self.create_author(
            photo.name, photo.head_url, headers=self.ios_headers
        )

        result = self.result(
            title=photo.caption,
            author=author,
            contents=contents,
            timestamp=photo.timestamp // 1000,
        )
        if photo_id:
            self.comment_service.attach(
                result,
                photo_id,
                lambda: kuaishou_comments.fetch(self, photo_id),
                stats=[
                    ("play", "播放", photo.view_count),
                    ("like", "点赞", photo.like_count),
                    ("favorite", "收藏", photo.collection_count),
                    ("share", "分享", photo.share_count),
                    ("reply", "评论", photo.comment_count),
                ],
            )
        return result


class CdnUrl(Struct):
    cdn: str
    url: str | None = None


class Atlas(Struct):
    music_cdn_list: list[CdnUrl] = field(name="musicCdnList", default_factory=list)
    cdn_list: list[CdnUrl] = field(name="cdnList", default_factory=list)
    size: list[dict] = field(name="size", default_factory=list)
    img_route_list: list[str] = field(name="list", default_factory=list)

    @property
    def img_urls(self):
        if len(self.cdn_list) == 0 or len(self.img_route_list) == 0:
            return []
        cdn = choice(self.cdn_list).cdn
        return [f"https://{cdn}/{url}" for url in self.img_route_list]

    @property
    def music_url(self) -> list[str] | None:
        return [item.url for item in self.music_cdn_list if item.url] or None


class ExtParams(Struct):
    atlas: Atlas = field(default_factory=Atlas)


class Photo(Struct):
    # 标题
    caption: str
    timestamp: int
    duration: int = 0
    """时长, 单位: 毫秒"""
    photo_id: str = field(default="", name="photoId")
    user_name: str = field(default="未知用户", name="userName")
    head_url: str | None = field(default=None, name="headUrl")
    cover_urls: list[CdnUrl] = field(name="coverUrls", default_factory=list)
    main_mv_urls: list[CdnUrl] = field(name="mainMvUrls", default_factory=list)
    ext_params: ExtParams = field(name="ext_params", default_factory=ExtParams)
    view_count: int | None = field(default=None, name="viewCount")
    like_count: int | None = field(default=None, name="likeCount")
    collection_count: int | None = field(default=None, name="collectionCount")
    share_count: int | None = field(default=None, name="shareCount")
    comment_count: int | None = field(default=None, name="commentCount")

    @property
    def name(self) -> str:
        return self.user_name.replace("\u3164", "").strip()

    @property
    def cover_url(self):
        return choice(self.cover_urls).url if len(self.cover_urls) != 0 else None

    @property
    def video_url(self):
        return choice(self.main_mv_urls).url if len(self.main_mv_urls) != 0 else None

    @property
    def img_urls(self):
        return self.ext_params.atlas.img_urls


class TusjohData(Struct):
    result: int
    photo: Photo | None = None


KuaishouInitState: TypeAlias = dict[str, TusjohData]
