import asyncio
from re import Match
from typing import Any, ClassVar

from bilibili_api import request_settings, select_client
from bilibili_api.opus import Opus
from bilibili_api.video import Video, VideoCodecs, VideoQuality
from msgspec import convert

from astrbot.api import logger

from ...config import PluginConfig
from ...data import ImageContent, MediaContent, Platform, SendGroup, TextContent
from ...exception import DownloadException, DurationLimitException
from ...live_photo import GalleryItem, build_gallery
from ...work_card import build_work
from ..base import (
    BaseParser,
    Downloader,
    ParseException,
    handle,
)
from .comment_renderer import BiliCommentRenderer
from .comment_service import BiliCommentService
from .common import LANG_PREFIX, OFFICIAL_CARD_PATTERN, PAGE_QUERY
from .login import BilibiliLogin
from .mirror import order_stream_urls, stream_headers, stream_urls_from_item
from .poster import BiliPosterRenderer
from .search import BiliSearch
from .space import BiliSpaceRenderer, fetch_space, space_image_urls, space_summary
from .web import BiliWebClient

# 选择客户端
select_client("curl_cffi")
# 模拟浏览器，第二参数数值参考 curl_cffi 文档
# https://curl-cffi.readthedocs.io/en/latest/impersonate.html
request_settings.set("impersonate", "chrome131")


class BilibiliParser(BaseParser):
    # 平台信息
    platform: ClassVar[Platform] = Platform(name="bilibili", display_name="B站")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        self.mycfg = config.parser.bilibili
        self.headers.update(
            {
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
            }
        )

        self.video_quality = (
            VideoQuality._360P
            if self.cfg.force_lowest_quality
            else getattr(
                VideoQuality, str(self.mycfg.video_quality).upper(), VideoQuality._720P
            )
        )
        self.video_codecs = [
            getattr(VideoCodecs, str(c).upper(), VideoCodecs.AVC)
            for c in (self.mycfg.video_codec_list or ["AVC"])
        ]
        self.login = BilibiliLogin(config)
        # 评论、搜索共用一个带指纹和登录态的 Web 客户端
        self.web = BiliWebClient(self)
        self.search = BiliSearch(self.web)
        # 海报和评论区都是 HTML 模板渲染, 共用解析器基类里的浏览器
        self.poster = (
            BiliPosterRenderer(self.html_renderer, config.cache_dir, config.timezone)
            if self.mycfg.poster_render_enable is not False
            else None
        )
        self.space_renderer = (
            BiliSpaceRenderer(self.html_renderer, config.timezone)
            if self.poster is not None
            else None
        )
        self.comment_merge_with_video = bool(self.mycfg.comment_merge_with_video)
        comment_limit = self.mycfg.comment_limit
        qr_check_max = self.mycfg.comment_qr_check_max
        self.comment_service = BiliCommentService(
            parser=self,
            renderer=BiliCommentRenderer(self.html_renderer, config.timezone),
            enabled=self.mycfg.comment_render_enable is not False,
            comment_limit=9 if comment_limit is None else int(comment_limit),
            enable_text_ad_filter=self.mycfg.comment_filter_text is not False,
            enable_qr_filter=bool(self.mycfg.comment_filter_qr),
            qr_check_max=4 if qr_check_max is None else int(qr_check_max),
            show_replies=self.mycfg.comment_show_replies is not False,
            web=self.web,
        )

    @handle("b23.tv", r"b23\.tv/[A-Za-z\d\._?%&+\-=/#]+")
    @handle("bili2233", r"bili2233\.cn/[A-Za-z\d\._?%&+\-=/#]+")
    async def _parse_short_link(self, searched: Match[str]):
        """解析短链"""
        url = f"https://{searched.group(0)}"
        return await self.parse_with_redirect(url)

    @handle("BV", r"^(?P<bvid>BV[0-9a-zA-Z]{10})(?:\s)?(?P<page_num>\d{1,3})?$")
    @handle(
        "/BV",
        rf"bilibili\.com{LANG_PREFIX}(?:/video)?/(?P<bvid>BV[0-9a-zA-Z]{{10}}){PAGE_QUERY}",
    )
    async def _parse_bv(self, searched: Match[str]):
        """解析视频信息"""
        bvid = str(searched.group("bvid"))
        page_num = int(searched.group("page_num") or 1)

        return await self.parse_video(bvid=bvid, page_num=page_num)

    @handle("bm", r"^bm(?P<bvid>BV[0-9a-zA-Z]{10})(?:\s(?P<page_num>\d{1,3}))?$")
    async def _parse_bv_bm(self, searched: Match[str]):
        bvid = searched.group("bvid")
        page = int(searched.group("page_num") or 1)
        _, a_urls = await self.extract_download_urls(bvid=bvid, page_index=page - 1)
        if not a_urls:
            raise ParseException("未找到音频链接")
        # 音频直链带签名参数, 按 BV 号 + 分 P 命名才能复用缓存
        audio = self.create_audio_content(
            self.downloader.download_audio(
                a_urls[0],
                audio_name=f"{bvid}-{page}-audio.m4a",
                headers=stream_headers(self.headers),
                proxy=self.proxy,
                backup_urls=a_urls[1:],
            )
        )
        return self.result(
            title=f"BiliBili_audio_{bvid}",
            contents=[audio],
            url=a_urls[0],
        )

    @handle("av", r"^av(?P<avid>\d{6,})(?:\s)?(?P<page_num>\d{1,3})?$")
    @handle(
        "/av",
        rf"bilibili\.com{LANG_PREFIX}(?:/video)?/av(?P<avid>\d{{6,}}){PAGE_QUERY}",
    )
    async def _parse_av(self, searched: Match[str]):
        """解析视频信息"""
        avid = int(searched.group("avid"))
        page_num = int(searched.group("page_num") or 1)

        return await self.parse_video(avid=avid, page_num=page_num)

    @handle("[卡片消息]", OFFICIAL_CARD_PATTERN)
    async def _parse_official_card(self, searched: Match[str]):
        """官 Bot 的小程序分享卡片只有标题没有链接, 拿标题去 B站搜同名视频"""
        bvid = await self.search_video_by_title(searched.group("title"))
        return await self.parse_video(bvid=bvid)

    @handle("/dynamic/", r"bilibili\.com/dynamic/(?P<dynamic_id>\d+)")
    @handle("t.bili", r"t\.bilibili\.com/(?P<dynamic_id>\d+)")
    async def _parse_dynamic(self, searched: Match[str]):
        """解析动态信息"""
        dynamic_id = int(searched.group("dynamic_id"))
        return await self.parse_dynamic(dynamic_id)

    # 手机网页版是 /h5/房间号, 旧版播放页是 /blanc/房间号
    @handle("live.bili", r"live\.bilibili\.com/(?:h5/|blanc/)?(?P<room_id>\d+)")
    async def _parse_live(self, searched: Match[str]):
        """解析直播信息"""
        room_id = int(searched.group("room_id"))
        return await self.parse_live(room_id)

    @handle("/favlist", r"favlist\?fid=(?P<fav_id>\d+)")
    async def _parse_favlist(self, searched: Match[str]):
        """解析收藏夹信息"""
        fav_id = int(searched.group("fav_id"))
        return await self.parse_favlist(fav_id)

    # 收藏夹链接也挂在空间路径下, 留给收藏夹规则处理
    @handle("space.bili", r"space\.bilibili\.com/(?P<mid>\d+)(?!\d|/favlist)")
    @handle("/space/", r"bilibili\.com/space/(?P<mid>\d+)(?!\d|/favlist)")
    async def _parse_space(self, searched: Match[str]):
        """解析个人空间"""
        return await self.parse_space(int(searched.group("mid")))

    @handle(
        "/bangumi/",
        r"bilibili\.com/bangumi/(?:play|media)/(?P<kind>ep|ss|md)(?P<number>\d+)",
    )
    async def _parse_bangumi(self, searched: Match[str]):
        """解析番剧、影视信息"""
        from .bangumi import parse_bangumi

        return await parse_bangumi(self, searched["kind"], searched["number"])

    @handle("/read/", r"bilibili\.com/read/cv(?P<read_id>\d+)")
    async def _parse_read(self, searched: Match[str]):
        """解析专栏信息"""
        read_id = int(searched.group("read_id"))
        return await self.parse_read_with_opus(read_id)

    @handle("/opus/", r"bilibili\.com/opus/(?P<opus_id>\d+)")
    async def _parse_opus(self, searched: Match[str]):
        """解析图文动态信息"""
        opus_id = int(searched.group("opus_id"))
        return await self.parse_opus(opus_id)

    async def parse_video(
        self,
        *,
        bvid: str | None = None,
        avid: int | None = None,
        page_num: int = 1,
    ):
        """解析视频信息

        Args:
            bvid (str | None): bvid
            avid (int | None): avid
            page_num (int): 页码
        """

        from .video import AIConclusion, VideoInfo

        video = await self._get_video(bvid=bvid, avid=avid)
        # 转换为 msgspec struct
        video_info = convert(await video.get_info(), VideoInfo)
        # 获取简介
        text = f"简介: {video_info.desc}" if video_info.desc else None
        # up
        author = self.create_author(video_info.owner.name, video_info.owner.face)
        # 处理分 p
        page_info = video_info.extract_info_with_page(page_num)

        # 获取 AI 总结（默认提示）
        ai_summary = ""
        if self.login._credential:
            try:
                cid = await video.get_cid(page_info.index)
                ai_conclusion = await video.get_ai_conclusion(cid)
                ai_conclusion = convert(ai_conclusion, AIConclusion)
                ai_summary = ai_conclusion.summary
            except Exception:
                ai_summary = "哔哩哔哩 cookie 未配置或失效, 无法使用 AI 总结"

        url = f"https://bilibili.com/{video_info.bvid}"
        url += f"?p={page_info.index + 1}" if page_info.index > 0 else ""

        # 视频下载 task
        async def download_video():
            try:
                output_path = self.cfg.cache_dir / f"{video_info.bvid}-{page_num}.mp4"
                if output_path.exists():
                    return output_path
                v_urls, a_urls = await self.extract_download_urls(
                    video=video, page_index=page_info.index
                )
                if page_info.duration > self.cfg.max_duration:
                    raise DurationLimitException
                if a_urls:
                    return await self.downloader.download_av_and_merge(
                        v_urls[0],
                        a_urls[0],
                        output_path=output_path,
                        headers=stream_headers(self.headers),
                        proxy=self.proxy,
                        v_backup_urls=v_urls[1:],
                        a_backup_urls=a_urls[1:],
                    )
                else:
                    return await self.downloader.streamd(
                        v_urls[0],
                        file_name=output_path.name,
                        headers=stream_headers(self.headers),
                        proxy=self.proxy,
                        backup_urls=v_urls[1:],
                    )
            except DownloadException:
                raise
            except Exception as e:
                logger.warning(f"[Bilibili] 视频下载失败: {e}")
                raise DownloadException(f"B站媒体下载失败: {e}") from e

        video_task = asyncio.create_task(download_video())
        video_content = self.create_video_content(
            video_task,
            page_info.cover,
            page_info.duration,
        )
        poster_task = None
        if self.poster is not None:
            poster_task = asyncio.create_task(
                self.poster.render(
                    video_info,
                    page_info,
                    cover=video_content.cover,
                    avatar=author.avatar,
                    url=url,
                    ai_summary=ai_summary,
                ),
                name=f"bili_poster_{video_info.bvid}",
            )
            # 发送链路异常时可能没人 await 它, 标记异常已取回, 别让 asyncio 刷屏
            poster_task.add_done_callback(lambda t: t.cancelled() or t.exception())
        comment_contents = self.comment_service.build_comment_image_content(
            video_info.aid,
            video_title=page_info.title,
            video_cover=page_info.cover,
            up_name=video_info.owner.name,
        )
        # 有海报时评论图直接拼在海报下面, 一次解析只发海报 + 视频两条
        if poster_task and comment_contents and not self.comment_merge_with_video:
            comments_task = comment_contents.pop().path_task
            poster_task = asyncio.create_task(
                self.poster.attach_comments(poster_task, comments_task),
                name=f"bili_poster_comments_{video_info.bvid}",
            )
            poster_task.add_done_callback(lambda t: t.cancelled() or t.exception())

        # 有海报时: 海报先单独发出来, 视频紧随其后, 不塞进合并转发里藏起来;
        # 没海报时沿用原版的默认发送策略。评论图默认作为第二组合并转发。
        main_group = SendGroup(
            contents=[video_content],
            force_merge=False if poster_task else None,
            render_card=True if poster_task else None,
        )
        if comment_contents and self.comment_merge_with_video:
            send_groups = [
                SendGroup(
                    contents=[video_content, *comment_contents],
                    force_merge=True,
                    render_card=main_group.render_card,
                    preserve_order=True,
                ),
            ]
        else:
            send_groups = [main_group]
            if comment_contents:
                send_groups.append(
                    SendGroup(
                        contents=comment_contents, force_merge=True, render_card=False
                    )
                )

        return self.result(
            url=url,
            title=page_info.title,
            timestamp=page_info.timestamp,
            text=text,
            author=author,
            contents=[video_content],
            send_groups=send_groups,
            card=poster_task,
            extra={"info": ai_summary},
        )

    async def parse_dynamic(self, dynamic_id: int):
        """解析动态信息

        Args:
            url (str): 动态链接
        """
        from bilibili_api.dynamic import Dynamic

        from .dynamic import DynamicData

        dynamic_ = Dynamic(dynamic_id, await self.login.credential)

        # 接口的 pub_ts 有时是字符串，宽松模式会转成整数
        dynamic_info = convert(
            await dynamic_.get_info(), DynamicData, strict=False
        ).item
        author = self.create_author(dynamic_info.name, dynamic_info.avatar)

        contents = await build_gallery(self, dynamic_info.gallery)

        result = self.result(
            title=dynamic_info.title,
            text=dynamic_info.text,
            timestamp=dynamic_info.timestamp,
            author=author,
            contents=contents,
        )
        return self._with_comments(
            result,
            dynamic_info.basic,
            next(iter(dynamic_info.image_urls), None),
            dynamic_info.modules.module_stat,
        )

    def _with_comments(
        self, result, basic: dict | None, cover: str | None, stat: dict | None
    ):
        """给动态、图文、专栏附上评论区; basic 里带着评论区的编号和类型"""
        basic = basic or {}
        oid, type_ = basic.get("comment_id_str"), basic.get("comment_type")
        if oid and type_:
            stat = stat or {}
            work = build_work(
                self,
                result.contents,
                avatar=result.author.avatar if result.author else None,
                timestamp=result.timestamp,
                stats=[
                    (icon, label, (stat.get(key) or {}).get("count"))
                    for icon, label, key in (
                        ("like", "点赞", "like"),
                        ("coin", "投币", "coin"),
                        ("favorite", "收藏", "favorite"),
                        ("share", "转发", "forward"),
                        ("reply", "评论", "comment"),
                    )
                ],
            )
            images = self.comment_service.build_comment_image_content(
                int(oid),
                int(type_),
                video_title=(result.title or result.text or "动态")[:80],
                video_cover=cover,
                up_name=result.author.name if result.author else "",
                work=work,
            )
            if images:
                result.extra_groups.append(
                    SendGroup(contents=images, force_merge=True, render_card=False)
                )
        return result

    async def parse_opus(self, opus_id: int):
        """解析图文动态信息

        Args:
            opus_id (int): 图文动态 id
        """
        opus = Opus(opus_id, await self.login.credential)
        return await self._parse_opus_obj(opus)

    async def parse_read_with_opus(self, read_id: int):
        """解析专栏信息, 使用 Opus 接口
        Args:
            read_id (int): 专栏 id
        """
        from bilibili_api.article import Article

        article = Article(read_id)
        return await self._parse_opus_obj(await article.turn_to_opus())

    async def _parse_opus_obj(self, bili_opus: Opus):
        """解析图文动态信息
        Args:
            opus_id (int): 图文动态 id
        Returns:
            ParseResult: 解析结果
        """
        from .opus import ImageNode, OpusItem, TextNode

        opus_info = await bili_opus.get_info()
        if not isinstance(opus_info, dict):
            raise ParseException("获取图文动态信息失败")
        # 转换为结构体，pub_ts 有时是字符串，宽松模式会转成整数
        opus_data = convert(opus_info, OpusItem, strict=False)
        logger.debug(f"opus_data: {opus_data}")
        author = self.create_author(*opus_data.name_avatar)
        # 按顺序处理图文内容（参考 parse_read 的逻辑）
        contents: list[MediaContent] = []
        current_text = ""
        cover_url = None
        nodes = list(opus_data.gen_text_img())
        images = [n for n in nodes if isinstance(n, ImageNode)]
        if (
            any(n.live_url for n in images)
            and self.mycfg.live_photo_enable is not False
        ):
            # 带实况的图文: 图片走实况图集, 文字集中作为正文
            contents = await build_gallery(
                self, [GalleryItem(n.url, n.live_url or None) for n in images]
            )
            cover_url = images[0].url
            nodes = [n for n in nodes if isinstance(n, TextNode)]
        for node in nodes:
            if isinstance(node, ImageNode):
                cover_url = cover_url or node.url
                contents.append(
                    self.create_graphics_content(
                        node.url, current_text.strip(), node.alt
                    )
                )
                current_text = ""
            elif isinstance(node, TextNode):
                current_text += node.text
        result = self.result(
            title=opus_data.title,
            author=author,
            timestamp=opus_data.timestamp,
            contents=contents,
            text=current_text.strip(),
        )
        basic = (opus_info.get("item") or {}).get("basic")
        return self._with_comments(result, basic, cover_url, opus_data.stat)

    async def parse_live(self, room_id: int):
        """解析直播信息

        Args:
            room_id (int): 直播 id

        Returns:
            ParseResult: 解析结果
        """
        from bilibili_api.live import LiveRoom

        from .live import RoomData

        room = LiveRoom(room_display_id=room_id, credential=await self.login.credential)
        info_dict = await room.get_room_info()

        room_data = convert(info_dict, RoomData)
        detail = room_data.detail(self.cfg.timezone)
        # 有图片时发送端不再发 text, 状态和人气要作为一项内容排在图片前面
        contents: list[MediaContent] = [
            TextContent(f"{room_data.title}\n主播: {room_data.name}\n{detail}")
        ]
        # 下载封面
        if cover := room_data.cover:
            cover_task = self.downloader.download_img(
                cover, headers=self.headers, proxy=self.proxy
            )
            contents.append(ImageContent(cover_task))

        # 下载关键帧
        if keyframe := room_data.keyframe:
            keyframe_task = self.downloader.download_img(
                keyframe, headers=self.headers, proxy=self.proxy
            )
            contents.append(ImageContent(keyframe_task))

        author = self.create_author(room_data.name, room_data.avatar)

        url = f"https://www.bilibili.com/blackboard/live/live-activity-player.html?enterTheRoom=0&cid={room_id}"
        return self.result(
            url=url,
            title=room_data.title,
            text=detail,
            contents=contents,
            send_groups=[SendGroup(contents, render_card=False, preserve_order=True)],
            author=author,
        )

    async def parse_favlist(self, fav_id: int):
        """解析收藏夹信息

        Args:
            fav_id (int): 收藏夹 id

        Returns:
            list[GraphicsContent]: 图文内容列表
        """
        from bilibili_api.favorite_list import get_video_favorite_list_content

        from .favlist import FavData

        # 只会取一页，20 个
        fav_dict = await get_video_favorite_list_content(fav_id)

        if fav_dict["medias"] is None:
            raise ParseException("收藏夹内容为空, 或被风控")

        favdata = convert(fav_dict, FavData)

        return self.result(
            title=favdata.title,
            timestamp=favdata.timestamp,
            author=self.create_author(favdata.info.upper.name, favdata.info.upper.face),
            contents=[
                self.create_graphics_content(fav.cover, fav.desc)
                for fav in favdata.medias
            ],
        )

    async def parse_space(self, mid: int):
        """解析个人空间: 只发一张空间卡片; 卡片发不出去时退回文字摘要"""
        info = await fetch_space(self, mid)
        card = info.user.card
        avatar_url, banner_url, cover_urls = space_image_urls(info)
        author = self.create_author(card.name, avatar_url or None)

        send_groups = []
        if self.space_renderer is not None:

            def download(url: str):
                if not url:
                    return None
                return self.downloader.download_img(
                    url, headers=self.headers, proxy=self.proxy
                )

            space_card = self.space_renderer.build(
                info,
                avatar=author.avatar,
                banner=download(banner_url),
                covers=[download(url) for url in cover_urls],
            )
            send_groups = [
                SendGroup(contents=[space_card], force_merge=False, render_card=False)
            ]

        return self.result(
            url=info.url,
            title=f"{card.name} 的个人空间",
            text=space_summary(info),
            author=author,
            send_groups=send_groups,
        )

    async def search_video_by_title(self, title: str) -> str:
        """按标题搜视频, 返回 bvid"""
        try:
            bvid = await self.search.find_video(title)
        except Exception as e:
            raise ParseException(f"B站搜索失败: {e}") from e
        if not bvid:
            raise ParseException("B站没有搜到完整同名视频，请发送 B站链接或 BV 号")
        return bvid

    async def _get_video(
        self, *, bvid: str | None = None, avid: int | None = None
    ) -> Video:
        """解析视频信息

        Args:
            bvid (str | None): bvid
            avid (int | None): avid
        """
        if avid:
            return Video(aid=avid, credential=await self.login.credential)
        elif bvid:
            return Video(bvid=bvid, credential=await self.login.credential)
        else:
            raise ParseException("avid 和 bvid 至少指定一项")

    async def extract_download_urls(
        self,
        video: Video | None = None,
        *,
        bvid: str | None = None,
        avid: int | None = None,
        page_index: int = 0,
    ) -> tuple[list[str], list[str] | None]:
        """解析视频下载链接

        Args:
            bvid (str | None): bvid
            avid (int | None): avid
            page_index (int): 页索引 = 页码 - 1

        Returns:
            视频、音频各自的链接列表，首个为主链，其余为备用镜像
        """

        from bilibili_api.video import (
            AudioStreamDownloadURL,
            VideoDownloadURLDataDetecter,
            VideoStreamDownloadURL,
        )

        if video is None:
            video = await self._get_video(bvid=bvid, avid=avid)

        # 获取下载数据
        download_url_data = await video.get_download_url(page_index=page_index)
        # bilibili-api 17.x 无法识别部分新返回的 hvc1 编码，先归一化为 HEV。
        for video_data in (download_url_data.get("dash") or {}).get("video") or []:
            if not isinstance(video_data, dict):
                continue
            codecs = video_data.get("codecs", "")
            if isinstance(codecs, str) and codecs.startswith("hvc1"):
                video_data["codecs"] = f"hev,{codecs}"

        try:
            detecter = VideoDownloadURLDataDetecter(download_url_data)
            streams = detecter.detect_best_streams(
                video_max_quality=self.video_quality,
                codecs=self.video_codecs,
                no_dolby_video=True,
                no_hdr=True,
            )
            if not streams:
                raise DownloadException("官方选择器未找到匹配的视频流")
            video_stream = streams[0]
            if not isinstance(video_stream, VideoStreamDownloadURL):
                raise DownloadException("未找到可下载的视频流")
            logger.debug(
                f"视频流质量: {video_stream.video_quality.name}, 编码: {video_stream.video_codecs}"
            )

            v_urls = order_stream_urls(video_stream.url, video_stream.backup_url)
            audio_stream = streams[1] if len(streams) > 1 else None
            if not isinstance(audio_stream, AudioStreamDownloadURL):
                return v_urls, None
            logger.debug(f"音频流质量: {audio_stream.audio_quality.name}")
            return v_urls, order_stream_urls(audio_stream.url, audio_stream.backup_url)
        except Exception as e:
            logger.warning(f"[Bilibili] 官方流选择失败，尝试手动兜底: {e}")
            return self._extract_download_urls_fallback(download_url_data)

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _codec_rank(codec: str, preferred: list[str]) -> int:
        codec_l = (codec or "").lower()
        if not codec_l:
            return len(preferred) + 8

        for idx, name in enumerate(preferred):
            name_l = name.lower()
            if name_l == "avc" and ("avc" in codec_l or "avc1" in codec_l):
                return idx
            if name_l in {"hev", "hevc"} and ("hev" in codec_l or "hvc" in codec_l):
                return idx
            if name_l == "av1" and ("av01" in codec_l or "av1" in codec_l):
                return idx
        return len(preferred) + 1

    def _preferred_codec_names(self) -> list[str]:
        names: list[str] = []
        for codec in self.video_codecs:
            name = str(getattr(codec, "name", "") or "").upper()
            if name:
                names.append(name)
            value = str(getattr(codec, "value", "") or "").upper()
            if value:
                names.append(value)
        return names or ["AVC"]

    def _extract_download_urls_fallback(
        self,
        data: dict[str, Any],
    ) -> tuple[list[str], list[str] | None]:
        """在 bilibili_api 流选择器遇到异常 payload 时手动挑流。

        移植说明：bilibili_api 的 detect_best_streams 在部分返回里会遇到
        video_codecs=None 并崩溃。这里只依赖接口原始 dict，优先选择配置范围
        内的最高画质和偏好编码，保证解析失败时能降级而不是炸出 AttributeError。
        """
        dash = data.get("dash") or {}
        videos = [
            item
            for item in dash.get("video") or []
            if isinstance(item, dict) and stream_urls_from_item(item)
        ]
        audios = [
            item
            for item in dash.get("audio") or []
            if isinstance(item, dict) and stream_urls_from_item(item)
        ]

        if videos:
            max_quality = self._safe_int(getattr(self.video_quality, "value", 64), 64)
            preferred_codecs = self._preferred_codec_names()

            def video_score(item: dict[str, Any]) -> tuple[int, int, int, int]:
                quality = self._safe_int(item.get("id"))
                within_quality = 0 if quality <= max_quality else 1
                codec_rank = self._codec_rank(
                    str(item.get("codecs") or ""),
                    preferred_codecs,
                )
                bandwidth = self._safe_int(item.get("bandwidth"))
                return (within_quality, codec_rank, -quality, -bandwidth)

            videos.sort(key=video_score)
            v_urls = stream_urls_from_item(videos[0])

            a_urls = None
            if audios:
                audios.sort(
                    key=lambda item: self._safe_int(item.get("bandwidth")),
                    reverse=True,
                )
                a_urls = stream_urls_from_item(audios[0])

            logger.debug(
                "[Bilibili] 手动流选择: "
                f"qn={videos[0].get('id')}, "
                f"codec={videos[0].get('codecs')}, "
                f"audio={bool(a_urls)}"
            )
            return v_urls, a_urls

        durls = data.get("durl") or []
        if durls and isinstance(durls[0], dict):
            v_urls = stream_urls_from_item(durls[0])
            if v_urls:
                logger.debug("[Bilibili] 手动流选择: durl")
                return v_urls, None

        raise DownloadException("未找到可下载的视频流")
