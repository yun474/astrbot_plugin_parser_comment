"""公众号、米游社、TapTap、Steam、Pixiv、老福特, 以及老平台新增的链接类型"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

for package in ("aiohttp", "yt_dlp", "aiofiles", "bs4", "msgspec", "PIL"):
    pytest.importorskip(package)

from stubs import ROOT, install_stubs


@pytest.fixture
def load(monkeypatch):
    install_stubs(monkeypatch)
    for name in [
        n for n in sys.modules if n.startswith(("core.parsers.", "core.search"))
    ]:
        monkeypatch.delitem(sys.modules, name)
    return lambda name: importlib.import_module(f"core.{name}")


@pytest.fixture
def make(load, tmp_path):
    """不走 __init__ 的解析器, 下载只记录不执行"""

    def _make(module: str, cls: str):
        mod = load(f"parsers.{module}")
        parser = object.__new__(getattr(mod, cls))
        parser.headers, parser.api_headers = {}, {}
        parser._session = None
        parser.cfg = SimpleNamespace(
            timezone=ZoneInfo("Asia/Shanghai"),
            prefer_video_size=90 << 20,
            cache_dir=tmp_path,
            common_timeout=15,
            proxy=None,
        )
        parser.downloader = SimpleNamespace(
            download_img=Mock(return_value=tmp_path / "i.jpg"),
            download_video=Mock(return_value=tmp_path / "v.mp4"),
            download_file=AsyncMock(),
            ytdlp_download_video_relaxed=Mock(return_value=tmp_path / "v.mp4"),
        )
        parser.mycfg = SimpleNamespace()
        parser.comment_service = SimpleNamespace(attach=lambda result, *_, **__: result)
        return mod, parser

    return _make


def parse(parser, url):
    keyword, searched = parser.search_url(url)
    return asyncio.run(parser.parse(keyword, searched))


def texts(result):
    return "\n".join(getattr(c, "text", "") or "" for c in result.contents)


def image_urls(parser):
    return [call.args[0] for call in parser.downloader.download_img.call_args_list]


def kinds(result):
    return [[type(c).__name__ for c in g.contents] for g in result.send_groups]


# ---------------- 公共部分 ----------------


def test_split_article_keeps_reading_order(load):
    post = load("parsers._post")
    parts = post.split_article(
        "<p>一<b>二</b></p><p style='display: none'>藏</p><script>x</script>"
        "<section><p>三</p><img data-src='//a.cn/1.jpg?w=1' src='loading.gif'></section>"
        "<img src='https://a.cn/1.jpg?w=2'><img src='https://bad.cn/x.png'><p>四<br>五</p>",
        base_url="https://a.cn/",
        allow_image=lambda url: "bad" not in url,
    )
    assert parts == ["一二\n三", post.Picture("https://a.cn/1.jpg?w=1"), "四\n五"]


def test_build_post_groups(make):
    mod, parser = make("lofter", "LofterParser")
    post = importlib.import_module("core.parsers._post")
    video = parser.create_video_content("https://v/1.mp4")

    def build(parts):
        return post.build_post(
            parser, title="标题", url="https://u", parts=parts, max_images=2
        )

    pictures = [post.Picture(f"https://a/{i}.jpg") for i in range(5)]
    result = build(["正文", *pictures, video])
    # 视频单独成组; 超出上限的图不下载, 但要说明
    assert kinds(result) == [
        ["TextContent"] * 2 + ["ImageContent"] * 2 + ["TextContent"],
        ["VideoContent"],
    ]
    assert result.send_groups[0].preserve_order
    assert "【老福特】标题\nhttps://u" in texts(result) and "其余 3 张" in texts(result)
    assert len(image_urls(parser)) == 2
    # 只有一条视频时沿用普通视频的发法, 配文长了就不能丢
    assert build(["短", video]).send_groups == []
    assert kinds(build(["长" * 300, video]))[1] == ["VideoContent"]


def test_pick_video(load):
    pick = load("parsers._post").pick_video
    streams = [
        {"url": "1080", "width": 1920, "height": 1080, "size": 30},
        {"url": "720", "width": 720, "height": 1280, "size": "20"},
        {"url": "480", "width": 854, "height": 480, "size": "5"},
    ]
    assert pick(streams, 100)["url"] == "720"
    assert pick(streams, 10)["url"] == "480"
    assert pick(streams, 1)["url"] == "480"
    assert pick([], 1) is None


# ---------------- 新平台 ----------------

WECHAT_DATA = r"""<script>window.cgiDataNew = {
  nick_name: '作者', content_noencode: '第一行\x0a第二行', ori_create_time: '1794724205' * 1,
  picture_page_info_list: [
    { cdn_url: 'https://mmbiz.qpic.cn/a/0?x=1\x26amp;amp;y=2', width: '1170' * 1,
      share_cover: { cdn_url: 'https://mmbiz.qpic.cn/cover', }, },
    { cdn_url: 'https://mmbiz.qpic.cn/b/0', poi_info: [ ], },
  ],
  video_page_infos: [ { video_id: 'wxv_1', mp_video_trans_info: [
    { format_id: '10002' * 1, width: '1280' * 1, height: '720' * 1, duration_ms: '112000' * 1,
      filesize: '100', url: 'http://mpvideo.qpic.cn/v.mp4?a=1\x26amp;b=2', }, ], }, ],
};</script>"""


def test_wechat_picture_post(make):
    _, parser = make("wechat_article", "WechatArticleParser")
    parser._fetch = AsyncMock(
        return_value=f'<meta property="og:title" content="标题">{WECHAT_DATA}'
    )
    result = parse(parser, "https://mp.weixin.qq.com/s/wl3j1pV0hb9GR6K-dYCOPQ")
    # 子对象里的同名字段不算正文图片
    assert image_urls(parser) == [
        "https://mmbiz.qpic.cn/a/0?x=1&y=2",
        "https://mmbiz.qpic.cn/b/0",
    ]
    assert "第一行\n第二行" in texts(result)
    assert (result.title, result.author.name, result.timestamp) == (
        "标题",
        "作者",
        1794724205,
    )


def test_wechat_article_with_video(make):
    _, parser = make("wechat_article", "WechatArticleParser")
    parser._fetch = AsyncMock(
        return_value='<meta property="og:title" content="标题"><a id="js_name"> 号 </a>'
        '<div id="js_content" style="visibility: hidden"><p>前</p>'
        '<iframe data-mpvid="wxv_1"></iframe><p>后</p><img data-src="https://x.com/ad.png"></div>'
        f'<script>var ct = "1739027580";</script>{WECHAT_DATA}'
    )
    result = parse(
        parser,
        "https://mp.weixin.qq.com/s?__biz=Mz==&amp;mid=1&idx=1&sn=ab&scene=21#rd",
    )
    assert result.url == "https://mp.weixin.qq.com/s?__biz=Mz%3D%3D&mid=1&idx=1&sn=ab"
    parser.downloader.download_video.assert_called_once()
    assert (
        parser.downloader.download_video.call_args.args[0]
        == "https://mpvideo.qpic.cn/v.mp4?a=1&b=2"
    )
    assert result.author.name == "号" and not image_urls(parser)


def stub_json(monkeypatch, module, *payloads):
    request = AsyncMock(side_effect=list(payloads))
    monkeypatch.setattr(module, "request_json", request)
    return request


def test_miyoushe(make, monkeypatch):
    mod, parser = make("miyoushe", "MiyousheParser")
    content = (
        '<p>文字</p><div class="ql-image"><img src="https://u/1.jpg">'
        '<div class="ql-image-mask">超链图片</div></div>'
    )
    post = {
        "game_id": 6,
        "subject": "标题",
        "content": content,
        "created_at": 1,
        "images": ["https://u/1.jpg", "https://u/2.jpg"],
    }
    stub_json(monkeypatch, mod, {"retcode": 0, "data": {"post": {"post": post}}})
    result = parse(parser, "https://m.miyoushe.com/sr?channel=beta/#/article/80158562")
    assert result.url == "https://www.miyoushe.com/sr/article/80158562"
    assert image_urls(parser) == ["https://u/1.jpg", "https://u/2.jpg"]
    assert "文字" in texts(result) and "超链图片" not in texts(result)
    assert parser._body('{"describe": "描述", "imgs": []}') == ["描述"]
    assert parser._body("1 < 2\n纯文字") == ["1 < 2\n纯文字"]


def test_taptap_rich_text(load):
    taptap = load("parsers.comments.taptap")
    parts, emotes = taptap.read_nodes(
        [
            {"type": "paragraph", "children": [
                {"text": "你好"},
                {"type": "tap_emoji", "text": "", "children": [{"text": "[表情_笑]"}], "info": {"img": {"original_url": "https://e"}}},
                {"type": "hashtag", "text": "#话题", "info": {}},
            ]},
            {"type": "image", "info": {"image": {"original_url": "https://i"}}},
            {"type": "paragraph", "children": [{"text": "再见"}]},
        ]
    )  # fmt: skip
    assert parts == ["你好[表情_笑]#话题", taptap.Picture("https://i"), "再见"]
    assert emotes == {"[表情_笑]": "https://e"}


STEAM_APP = {
    "name": "游戏",
    "short_description": "A &amp; B",
    "developers": ["甲"],
    "publishers": ["甲"],
    "header_image": "https://h",
    "screenshots": [{"path_full": f"https://s/{i}"} for i in range(9)],
    "movies": [{"id": 7, "hls_h264": "https://m.m3u8"}, {"id": 8, "hls_h264": "x"}],
    "price_overview": {
        "final_formatted": "¥ 1",
        "initial_formatted": "¥ 2",
        "discount_percent": 50,
    },
}


def test_steam(make, monkeypatch):
    mod, parser = make("steam", "SteamParser")
    monkeypatch.setattr(
        mod.steam_comments,
        "query",
        AsyncMock(
            return_value={
                "query_summary": {"total_reviews": 200, "total_positive": 193}
            }
        ),
    )
    url = "https://store.steampowered.com/app/10/x/"
    # 国区查不到时换美区
    stub_json(
        monkeypatch,
        mod,
        {"10": {"success": False}},
        {"10": {"success": True, "data": STEAM_APP}},
    )
    result = parse(parser, url)
    assert "价格：¥ 1（-50%，原价 ¥ 2）" in texts(result)
    assert (
        "96%" in texts(result)
        and "国区商店不可见" in texts(result)
        and "A & B" in texts(result)
    )
    assert image_urls(parser) == ["https://h", *(f"https://s/{i}" for i in range(4))]
    parser.downloader.ytdlp_download_video_relaxed.assert_called_once()

    parser.downloader.download_img.reset_mock()
    adult = {**STEAM_APP, "content_descriptors": {"ids": [1, 3]}}
    stub_json(monkeypatch, mod, {"10": {"success": True, "data": adult}})
    assert "成人内容" in texts(parse(parser, url)) and not image_urls(parser)


@pytest.mark.parametrize("rating", [{"xRestrict": 1}, {"xRestrict": 2}, {}])
@pytest.mark.parametrize(
    "url",
    [
        "https://www.pixiv.net/en/artworks/123456",
        "https://www.pixiv.net/novel/show.php?id=123456",
    ],
)
def test_pixiv_ignores_r18(make, load, rating, url):
    _, parser = make("pixiv", "PixivParser")
    parser.ajax = AsyncMock(
        return_value={"title": "x", "coverUrl": "https://c", **rating}
    )
    with pytest.raises(load("exception").ParseException, match="R18"):
        parse(parser, url)
    parser.ajax.assert_awaited_once()
    assert not image_urls(parser)


def test_pixiv_pages_and_pid(make):
    _, parser = make("pixiv", "PixivParser")

    def pages(count):
        return [
            {"urls": {"original": f"o{i}", "regular": f"r{i}"}} for i in range(count)
        ]

    work = {
        "title": "t",
        "xRestrict": 0,
        "illustType": 1,
        "createDate": "2022-07-25T17:35:00+00:00",
        "tags": {"tags": [{"tag": "猫", "translation": {"en": "cat"}}]},
    }
    parser.ajax = AsyncMock(side_effect=[work, pages(40)])
    result = parse(parser, " pid：12345678 ")
    assert image_urls(parser) == [f"r{i}" for i in range(30)]
    assert "其余 10 张" in texts(result) and "#猫（cat）" in texts(result)
    assert result.timestamp == 1658770500
    # 夹在聊天里的 pid 不触发
    from core.exception import ParseException

    for text in ("我的 pid 12345678 被杀了", "pid 1234"):
        with pytest.raises(ParseException):
            parser.search_url(text)


def test_pixiv_gif_and_novel(load, tmp_path):
    from PIL import Image

    pixiv = load("parsers.pixiv")
    archive = tmp_path / "u.zip"
    with zipfile.ZipFile(archive, "w") as pack:
        for name, color in (("0.jpg", "red"), ("1.jpg", "blue")):
            Image.new("RGB", (40, 20), color).save(tmp_path / name)
            pack.write(tmp_path / name, name)
    frames = [{"file": "0.jpg", "delay": 100}, {"file": "1.jpg", "delay": 250}]
    target = pixiv.make_gif(archive, frames, tmp_path / "out.gif")
    with Image.open(target) as gif:
        assert (gif.n_frames, gif.size) == (2, (40, 20))
        gif.seek(1)
        assert gif.info["duration"] == 250
    assert (
        pixiv.clean_novel(
            "[chapter:一][[rb:漢 > かん]][newpage][[jumpuri:站 > https://x]][jump:2]"
        )
        == "一\n漢（かん）\n\n站（https://x）"
    )


def test_lofter(make, monkeypatch):
    mod, parser = make("lofter", "LofterParser")
    signed = "https://img.cn/a.jpg?imageView&text=QC%2B=&type=jpg%7Cwatermark"
    post = {
        "id": 1,
        "title": "",
        "content": '<p>正文</p><img src="https://img.cn/a.jpg">',
        "photoLinks": json.dumps(
            [
                {"orign": "https://img.cn/a.jpg?x"},
                {"orign": signed.replace("a.jpg", "b.jpg")},
            ]
        ),
        "publishTime": 1764835200473,
        "blogInfo": {"blogName": "someone", "blogNickName": "某人"},
        "tagList": ["标签"],
    }
    request = stub_json(
        monkeypatch,
        mod,
        {"meta": {"status": 200}, "response": {"posts": [{"post": post}]}},
    )
    result = parse(parser, "https://someone.lofter.com/post/1faf7c47_34cbb4c8e")
    assert request.await_args.kwargs["data"] == {
        "targetblogid": "531594311",
        "postid": "14172245134",
    }
    # 正文和图集里的同一张图只发一次, 链接保持原有编码
    assert image_urls(parser) == [
        "https://img.cn/a.jpg",
        signed.replace("a.jpg", "b.jpg"),
    ]
    assert result.url == "https://someone.lofter.com/post/1faf7c47_34cbb4c8e"
    assert result.timestamp == 1764835200 and "#标签" in texts(result)


# ---------------- 老平台补充 ----------------


def test_bangumi(load, make, monkeypatch):
    _, parser = make("lofter", "LofterParser")
    bangumi = load("parsers.bilibili.bangumi")
    season = {
        "title": "番", "type": 1, "cover": "http://c/s.jpg", "evaluate": "简介",
        "episodes": [{"id": 2, "show_title": "第2话", "cover": "http://c/2.jpg", "pub_time": 5}],
    }  # fmt: skip
    ok = {"code": 0, "result": season}
    request = stub_json(
        monkeypatch,
        bangumi,
        ok,
        {"code": 0, "result": {"media": {"season_id": 9}}},
        ok,
        {"code": -404},
    )
    result = asyncio.run(bangumi.parse_bangumi(parser, "ep", "2"))
    assert (result.title, result.timestamp) == ("番 第2话", 5)
    assert image_urls(parser) == ["https://c/2.jpg"]
    result = asyncio.run(bangumi.parse_bangumi(parser, "md", "1"))
    assert result.url.endswith("/ss9") and request.await_args.kwargs["params"] == {
        "season_id": "9"
    }
    with pytest.raises(load("exception").ParseException, match="下架"):
        asyncio.run(bangumi.parse_bangumi(parser, "ss", "3"))


def test_bilibili_live_sends_status_with_cover(make, monkeypatch):
    pytest.importorskip("bilibili_api")
    from bilibili_api import live as bili_live
    from test_bilibili_live import room_payload

    _, parser = make("bilibili", "BilibiliParser")

    class Login:
        @property
        async def credential(self):
            return None

    parser.login = Login()
    room = SimpleNamespace(
        get_room_info=AsyncMock(return_value=room_payload(live_status=1))
    )
    monkeypatch.setattr(bili_live, "LiveRoom", lambda **_: room)
    result = parse(parser, "https://live.bilibili.com/6")
    assert kinds(result) == [["TextContent", "ImageContent"]]
    assert result.send_groups[0].preserve_order
    text = texts(result)
    assert "主播: 主播" in text and "🔴 直播中 · 4.6万人气" in text


def test_douyin_live_page(load, make, monkeypatch):
    live = load("parsers.douyin.live")
    data = json.dumps(
        {"roomStore": {"roomInfo": {}}}, separators=(",", ":")
    ) + json.dumps(
        {
            "roomInfo": {
                "room": {"title": "直播", "status": 2, "user_count_str": "3万"},
                "anchor": {"nickname": "主播"},
            }
        },
        separators=(",", ":"),
    )
    # 数据会在任意位置被切成两段
    page = "".join(
        f"<script nonce=x>self.__pace_f.push({json.dumps([1, chunk])})</script>"
        for chunk in (data[:60], data[60:])
    )
    monkeypatch.setattr(live, "_page", AsyncMock(return_value=page))
    _, parser = make("lofter", "LofterParser")
    result = asyncio.run(live.parse_live(parser, "80017709309"))
    assert (
        result.title == "直播"
        and "主播" in texts(result)
        and "人气：3万" in texts(result)
    )
    assert live.read_room("<html></html>") == {}


def test_tiktok_only_photo_uses_third_party(load, make, monkeypatch):
    photo = load("parsers.tiktok_photo")
    payload = {
        "code": 0,
        "data": {
            "title": "文案",
            "images": ["https://p/1", "https://p/2"],
            "author": {"nickname": "A"},
        },
    }
    request = stub_json(monkeypatch, photo, payload)
    _, parser = make("tiktok", "TikTokParser")
    parser.cookiejar = SimpleNamespace(cookie_file="c")
    parser.get_redirect_url = AsyncMock(
        return_value="https://www.tiktok.com/@a/photo/1?share=me"
    )
    result = parse(parser, "https://www.tiktok.com/t/ZPabc/")
    assert request.await_args.kwargs["params"] == {
        "url": "https://www.tiktok.com/@a/photo/1"
    }
    assert "文案" in texts(result) and len(image_urls(parser)) == 2

    info = SimpleNamespace(
        thumbnail="t", title="v", channel="c", duration=1, timestamp=1
    )
    parser.downloader.ytdlp_extract_info = AsyncMock(return_value=info)
    parser.downloader.ytdlp_download_video = Mock()
    parse(parser, "https://www.tiktok.com/@a/video/2")
    request.assert_awaited_once()


def test_instagram_story(make, load, tmp_path):
    _, parser = make("instagram", "InstagramParser")
    url = "https://www.instagram.com/stories/some.one/3500000000000000000/?igsh=x"
    cookie = tmp_path / "cookie.txt"
    parser.cookiejar = SimpleNamespace(cookie_file=cookie)
    error = load("exception").ParseException
    with pytest.raises(error, match="Cookie"):
        parse(parser, url)
    cookie.touch()
    parser._gallery_dl_image_urls = AsyncMock(
        return_value=["https://i/a.mp4?s=1", "https://i/b.jpg?s=1"]
    )
    result = parse(parser, url)
    assert [type(c).__name__ for c in result.contents] == [
        "VideoContent",
        "ImageContent",
    ]
    assert parser._gallery_dl_image_urls.await_args.args[0].endswith(
        "/some.one/3500000000000000000/"
    )
    with pytest.raises(error):
        parser.search_url("https://www.instagram.com/stories/highlights/123/")


# ---------------- 接入 ----------------


def test_links_go_to_the_right_parser(load):
    for module in (
        "wechat_article",
        "miyoushe",
        "taptap",
        "steam",
        "pixiv",
        "lofter",
        "shipinhao",
        "bilibili",
        "douyin",
        "acfun",
        "tiktok",
        "instagram",
    ):
        load(f"parsers.{module}")
    patterns = []
    for cls in load("parsers.base").BaseParser._registry:
        patterns += [(k, p, cls.platform.name, cls) for k, p in cls._key_patterns]
    keywords = [k for k, *_ in patterns]
    assert len(keywords) == len(set(keywords))
    patterns.sort(key=lambda item: -len(item[0]))

    def match(text):
        for keyword, pattern, name, cls in patterns:
            if keyword in text and pattern.search(text):
                return name, cls._handlers[keyword].__name__
        return None

    for text, expected in {
        "https://mp.weixin.qq.com/s/rG9cRYqHIwTc7-bR2qCIEg": ("wechat_article", "_parse"),
        "https://act.miyoushe.com/ys/ugc_community/mx/#/pages/level-detail/index?id=1&region=cn_gf01": ("miyoushe", "_parse_level"),
        "https://www.miyoushe.com/ys/article/58855369": ("miyoushe", "_parse_post"),
        "https://www.taptap.cn/explore/314449397112898515": ("taptap", "_parse"),
        "https://store.steampowered.com/app/2358720/_/": ("steam", "_parse"),
        "https://www.pixiv.net/novel/show.php?id=1": ("pixiv", "_parse_novel"),
        "https://www.pixiv.net/artworks/1": ("pixiv", "_parse_artwork"),
        "https://s.lofter.com/-s/abc": ("lofter", "_parse_short"),
        "https://a.lofter.com/post/1f_2e": ("lofter", "_parse_post"),
        "https://www.bilibili.com/bangumi/play/ep327584?spm=1": ("bilibili", "_parse_bangumi"),
        "https://live.douyin.com/80017709309": ("douyin", "_parse_live"),
        "https://webcast.amemv.com/douyin/webcast/reflow/75?x=1": ("douyin", "_parse_shared_live"),
        "https://m.acfun.cn/communityCircle/moment/5149844": ("acfun", "_parse_moment"),
        "https://www.acfun.cn/v/ac4621380": ("acfun", "_parse"),
        "https://www.instagram.com/stories/a/1/": ("instagram", "_parse_story"),
        "https://www.instagram.com/p/abc/": ("instagram", "_parse"),
        "https://mp.weixin.qq.com/mp/profile_ext?action=home": None,
        "https://www.taptap.cn/app/168332": None,
    }.items():  # fmt: skip
        assert match(text) == expected, text


def test_new_platforms_are_configurable(load):
    schema = json.loads((ROOT / "_conf_schema.json").read_text("utf-8-sig"))
    templates = schema["parsers_template"]["templates"]
    default = json.loads((ROOT / "default_template.json").read_text("utf-8-sig"))
    enabled = {item["__template_key"] for item in default}
    styles = load("comment_card").STYLES
    for name in ("miyoushe", "taptap", "steam", "pixiv", "lofter", "wechat_article"):
        items = templates[name]["items"]
        assert ("comment" in items) == (name in styles)
        assert items["use_proxy"]["default"] == (name in ("steam", "pixiv"))
        assert name not in enabled


STEAM_ROWS = """<a class="search_result_row" data-ds-appid="2358720"><div class="search_capsule">
<img src="https://c.jpg"></div><span class="title">黑神话</span><div class="search_released">2024 年</div>
<div class="discount_pct">-30%</div><div class="discount_final_price">¥187.60</div></a>
<a class="search_result_row" data-ds-bundleid="9"><span class="title">捆绑包</span></a>"""


def test_search(load, make, monkeypatch):
    community = load("search.community")
    _, steam = make("steam", "SteamParser")
    stub_json(monkeypatch, community, {"results_html": STEAM_ROWS})
    (item,) = asyncio.run(community.steam(steam, "黑神话", 1))
    assert (item.title, item.cover, item.stats) == (
        "黑神话",
        "https://c.jpg",
        ["¥187.60", "-30%"],
    )
    assert steam.search_url(item.url)[1]["appid"] == "2358720"

    _, pixiv = make("pixiv", "PixivParser")
    rows = [
        {"id": "12345", "title": "ok", "xRestrict": 0},
        {"id": "2", "xRestrict": 1},
        {"id": "3"},
        {"isAdContainer": True},
    ]
    pixiv.ajax = AsyncMock(return_value={"illustManga": {"data": rows}})
    assert [i.title for i in asyncio.run(community.pixiv(pixiv, "A/B", 1))] == ["ok"]
    assert pixiv.ajax.await_args.args[0] == "search/artworks/A%2FB"

    _, parser = make("lofter", "LofterParser")
    row = {
        "postData": {
            "postView": {"id": 14172245134, "blogId": 531594311, "title": "t"}
        },
        "blogInfo": {"blogName": "b"},
    }
    stub_json(monkeypatch, community, {"data": {"list": [row]}})
    (item,) = asyncio.run(community.lofter(parser, "#原神", 2))
    assert item.url == "https://b.lofter.com/post/1faf7c47_34cbb4c8e"
    assert community.request_json.await_args.kwargs["data"]["tag"] == "原神"
