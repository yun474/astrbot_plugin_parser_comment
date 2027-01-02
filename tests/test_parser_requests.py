"""TikTok / 微博 / 视频号 / NGA / 小黑盒 的请求和正文处理"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

for package in ("aiohttp", "yt_dlp", "aiofiles", "bs4", "msgspec"):
    pytest.importorskip(package)

from stubs import install_stubs


@pytest.fixture
def load(monkeypatch):
    install_stubs(monkeypatch)

    def _load(name):
        monkeypatch.delitem(sys.modules, f"core.parsers.{name}", raising=False)
        return importlib.import_module(f"core.parsers.{name}")

    return _load


class Response:
    """离开上下文后不能再读响应体，和 aiohttp 释放连接后的表现一致"""

    def __init__(self, body=b"", status=200, headers=None):
        self.body, self.status, self.headers = body, status, headers or {}
        self.reason, self.open = "", False

    async def __aenter__(self):
        self.open = True
        return self

    async def __aexit__(self, *_):
        self.open = False

    async def read(self):
        assert self.open, "连接已释放"
        return self.body


def test_tiktok_short_link_has_scheme_and_cookie(load):
    module = load("tiktok")
    parser = object.__new__(module.TikTokParser)
    parser.headers = {}
    parser.cfg = SimpleNamespace(proxy=None)
    parser.cookiejar = SimpleNamespace(cookie_file="cookies.txt")
    parser.get_redirect_url = AsyncMock(
        return_value="https://www.tiktok.com/@a/video/1"
    )
    info = SimpleNamespace(
        thumbnail="t", title="标题", channel="c", duration=1, timestamp=1
    )
    parser.downloader = SimpleNamespace(
        ytdlp_extract_info=AsyncMock(return_value=info),
        download_img=Mock(),
        ytdlp_download_video=Mock(),
    )
    _, searched = parser.search_url("看 https://vm.tiktok.com/ZMabc/")
    asyncio.run(parser._parse(searched))
    parser.get_redirect_url.assert_awaited_once_with("https://vm.tiktok.com/ZMabc/")
    kwargs = parser.downloader.ytdlp_extract_info.await_args.kwargs
    assert kwargs["cookiefile"] == "cookies.txt"


def test_weibo_reads_body_before_release(load):
    module = load("weibo")
    parser = object.__new__(module.WeiBoParser)
    parser.headers = {}
    body = Response(b'{"ok":1,"data":{}}', headers={"content-type": "application/json"})
    parser._session = SimpleNamespace(closed=False, get=Mock(return_value=body))
    parser.build_weibo_data = AsyncMock(return_value="RESULT")
    data = SimpleNamespace(id="", raw=None)
    module.msgspec = SimpleNamespace(
        json=SimpleNamespace(
            decode=lambda raw, type: SimpleNamespace(
                data=vars(data).update(raw=raw) or data
            )
        )
    )
    assert asyncio.run(parser.parse_weibo_id("1")) == "RESULT"
    parser.build_weibo_data.assert_called_once_with(data)
    assert data.raw == body.body


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        (
            "https://channels.weixin.qq.com/x?id=1",
            "https://channels.weixin.qq.com/x?id=1",
        ),
        ("", "https://weixin.qq.com/sph/abc"),
    ],
)
def test_shipinhao_short_link(load, location, expected):
    parser = object.__new__(load("shipinhao").ShipinhaoParser)
    parser.headers = {}
    response = Response(status=301, headers={"Location": location})
    parser._session = SimpleNamespace(closed=False, get=Mock(return_value=response))
    url = asyncio.run(parser._resolve_short_url("https://weixin.qq.com/sph/abc"))
    assert url == expected


@pytest.mark.parametrize(
    "raw",
    [
        "./mon_1/a.jpg",
        "mon_1/a.jpg",
        "https://img.nga.178.com/attachments/mon_1/a.jpg",
        "https://img.nga.cn/attachments/mon_1/a.jpg",
    ],
)
def test_nga_image_url(load, raw):
    parser = object.__new__(load("nga").NGAParser)
    parser.base_img_url = "https://img.nga.cn/attachments"
    assert parser._image_url(raw) == "https://img.nga.cn/attachments/mon_1/a.jpg"


def test_xiaoheihe_body_keeps_order(load):
    parser = object.__new__(load("xiaoheihe").XiaoheiheParser)
    host = "https://imgheybox.max-c.com/bbs"
    blocks = [
        {"type": "html", "text": f'<p>一</p><img src="{host}/1.png"/><p>二</p>'},
        {"type": "text", "text": "三"},
        {"type": "img", "url": f"{host}/2.png"},
        {"type": "img", "url": f"{host}/1.png?x=1"},
        {"type": "text", "text": "四"},
    ]
    assert parser._parse_body_segments({"text": json.dumps(blocks)}) == [
        ("text", "一"),
        ("image", f"{host}/1.png"),
        ("text", "二\n\n三"),
        ("image", f"{host}/2.png"),
        ("text", "四"),
    ]
    assert parser._parse_body_segments({"text": "纯文字"}) == [("text", "纯文字")]


@pytest.mark.parametrize(
    ("heights", "expected"),
    [((1080, 720, 540, 360), 720), ((540, 360), 540), ((1080,), 1080)],
)
def test_acfun_picks_quality_by_height(load, heights, expected):
    module = load("acfun")
    parser = object.__new__(module.AcfunParser)
    parser.headers, parser.cfg = {}, SimpleNamespace(max_size=90 << 20)
    streams = [{"url": f"u{h}", "width": h * 2, "height": h} for h in heights]
    play = json.dumps({"adaptationSet": [{"representation": streams}]})
    info = {
        "title": "t",
        "description": "一\r<br/>A&amp;amp;B",
        "viewCount": 12345,
        "bananaCount": 6,
        "currentVideoInfo": {"ksPlayJson": play, "durationMillis": 140800},
    }
    page = json.dumps(json.dumps(info, ensure_ascii=False), ensure_ascii=False)[1:-1]
    response = Response()
    response.text = AsyncMock(return_value=f"window.videoInfo ={page}</script>")
    parser._session = SimpleNamespace(get=Mock(return_value=response), closed=False)
    url, _, description, *rest = asyncio.run(parser.parse_video_info("https://a"))
    assert url == f"u{expected}"
    assert description == "一\nA&B"
    assert rest[-2] == 140.8
    stats = {label: value for _, label, value in rest[-1]}
    assert (stats["播放"], stats["香蕉"], stats["弹幕"]) == (12345, 6, None)


def test_kuaishou_duration_is_converted_to_seconds(load):
    module = load("kuaishou")
    parser = object.__new__(module.KuaiShouParser)
    parser.headers = parser.ios_headers = {}
    parser.get_redirect_url = AsyncMock(return_value="https://a/fw/photo/3x")
    photo = {
        "caption": "标题",
        "timestamp": 1798363522000,
        "duration": 11180,
        "viewCount": 5,
        "mainMvUrls": [{"cdn": "c", "url": "https://v"}],
    }
    state = json.dumps({"k": {"result": 1, "photo": photo}})
    response = Response()
    response.text = AsyncMock(return_value=f"window.INIT_STATE = {state}</script>")
    parser._session = SimpleNamespace(get=Mock(return_value=response), closed=False)
    parser.cfg = SimpleNamespace(proxy=None)
    parser.downloader = SimpleNamespace(
        download_img=Mock(), download_video=Mock(return_value=None)
    )
    parser.comment_service = SimpleNamespace(attach=Mock())
    _, searched = parser.search_url("https://v.kuaishou.com/abc")
    result = asyncio.run(parser._parse_v_kuaishou(searched))
    assert result.contents[0].duration == 11.18
    stats = parser.comment_service.attach.call_args.kwargs["stats"]
    assert stats[0] == ("play", "播放", 5)


def test_unexpected_error_becomes_readable_message(load):
    module = load("acfun")
    parser = object.__new__(module.AcfunParser)
    parser.parse_video_info = AsyncMock(side_effect=KeyError("data"))
    keyword, searched = parser.search_url("https://www.acfun.cn/v/ac1")
    with pytest.raises(sys.modules["core.exception"].ParseException) as caught:
        asyncio.run(parser.parse(keyword, searched))
    assert "作品可能已删除" in str(caught.value)


def test_douyin_falls_back_to_other_share_domain(load):
    module = load("douyin")
    parser = object.__new__(module.DouyinParser)
    page = json.dumps({"loaderData": {}})
    asked = []

    async def fetch(url):
        asked.append(url)
        if "iesdouyin" in url:
            raise module.ClientError("连接被重置")
        return f"window._ROUTER_DATA = {page}</script>"

    parser._fetch_share_page = fetch
    video = importlib.import_module("core.parsers.douyin.video")
    item = object()
    info = SimpleNamespace(unavailable_reason=None, item_list=[item])
    parsed = SimpleNamespace(video_info_res=info)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module.msgspec.json, "decode", lambda *_, **__: parsed)
        url, found = asyncio.run(parser._load_share_data("video", "1"))
    assert video.RouterData and found is item
    assert "m.douyin.com" in url and len(asked) == 2


@pytest.mark.parametrize(
    ("reason", "web"), [("h265_video", True), ("SYSTEM_ITEM_NOT_EXIST", False)]
)
def test_douyin_hidden_share_page_falls_back_to_web(load, monkeypatch, reason, web):
    """分享页不展示 H.265 视频时改走网页版, 真正被删的作品不浪费时间"""
    module = load("douyin")
    detail = load("douyin.web_detail")
    loader = AsyncMock(return_value="DATA")
    monkeypatch.setattr(detail, "load_video_data", loader)
    parser = object.__new__(module.DouyinParser)
    parser._fetch_share_page = AsyncMock(
        return_value="<script>window._ROUTER_DATA = "
        + json.dumps(
            {
                "loaderData": {
                    "video_(id)/page": {
                        "videoInfoRes": {
                            "item_list": [],
                            "filter_list": [{"filter_reason": reason}],
                        }
                    }
                }
            }
        )
        + "</script>"
    )
    if web:
        assert asyncio.run(parser._load_share_data("video", "1"))[1] == "DATA"
    else:
        with pytest.raises(module.ParseException, match=reason):
            asyncio.run(parser._load_share_data("video", "1"))
        loader.assert_not_awaited()


def test_weibo_text_restores_escaped_symbols(load):
    """先去标签再还原转义, 正文里写的 <b> 不会被当成标签删掉"""
    weibo = load("weibo")
    data = weibo.WeiboData(
        user=weibo.User(id=1, screen_name="甲", profile_image_url=""),
        text='人&gt; &lt;b&gt; A&amp;B<br /><a href="x">#猫#</a>',
        bid="b",
        created_at="",
    )
    assert data.text_content == "人> <b> A&B\n#猫#"
