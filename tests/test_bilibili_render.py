"""B站海报 / 评论区渲染的数据组装测试 (不起浏览器, 只验证模板输入和 HTML 片段)"""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from stubs import install_stubs


@pytest.fixture
def bili(monkeypatch: pytest.MonkeyPatch):
    install_stubs(monkeypatch)
    bilibili_pkg = types.ModuleType("core.parsers.bilibili")
    bilibili_pkg.__path__ = [
        str(Path(__file__).resolve().parents[1] / "core" / "parsers" / "bilibili")
    ]
    monkeypatch.setitem(sys.modules, "core.parsers.bilibili", bilibili_pkg)
    for name in (
        "core.html_render",
        "core.work_card",
        "core.parsers.bilibili.common",
        "core.parsers.bilibili.video",
        "core.parsers.bilibili.poster",
        "core.parsers.bilibili.web",
        "core.parsers.bilibili.search",
        "core.parsers.bilibili.comment_renderer",
        "core.parsers.bilibili.comment_service",
    ):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return SimpleNamespace(
        html_render=importlib.import_module("core.html_render"),
        common=importlib.import_module("core.parsers.bilibili.common"),
        video=importlib.import_module("core.parsers.bilibili.video"),
        poster=importlib.import_module("core.parsers.bilibili.poster"),
        renderer=importlib.import_module("core.parsers.bilibili.comment_renderer"),
        service=importlib.import_module("core.parsers.bilibili.comment_service"),
        search=importlib.import_module("core.parsers.bilibili.search"),
    )


class FakeHtml:
    def __init__(self, cache_dir: Path = Path(".")):
        self.calls = []
        self.cache_dir = cache_dir

    async def render(self, template, context, out_path, *, selector="#root"):
        self.calls.append((template, context))
        return out_path

    async def render_cached(self, template, context, name):
        # 模拟真实实现的命名 (名称_内容摘要.jpg), 摘要用固定值代替
        return await self.render(template, context, self.cache_dir / f"{name}_fake.jpg")


def test_comment_image_cache_reuses_work_and_changes_with_message(bili, tmp_path):
    from unittest.mock import AsyncMock

    async def run():
        parser = SimpleNamespace(cfg=SimpleNamespace(cache_dir=tmp_path))
        svc = bili.service.BiliCommentService(parser, FakeHtml())
        c = bili.renderer.BiliComment(
            rpid="1", mid=1, uname="u", message="first", avatar_url=""
        )
        svc._fetch_comments = AsyncMock(return_value=([c], 1))
        svc._attach_assets = AsyncMock(return_value=None)

        async def render(path, *args, **kwargs):
            path.write_bytes(b"image" * 30)
            return path

        svc.renderer.render = AsyncMock(side_effect=render)

        async def build():
            return await svc._build_comment_image(
                123, 1, video_title="标题", video_cover=None, up_name="UP"
            )

        first, second = await asyncio.gather(build(), build())
        assert first == second == await build()
        svc._fetch_comments.assert_awaited_once()
        svc.renderer.render.assert_awaited_once()
        svc.image_cache._ready.clear()
        c.message = "edited"
        assert await build() != first
        await svc.image_cache.close()

    asyncio.run(run())


def reply(rpid, message, *, mid=1, sub=(), **extra):
    item = {
        "rpid": rpid,
        "mid": mid,
        "like": 12,
        "ctime": 1_700_000_000,
        "rcount": len(sub),
        "content": {"message": message, "pictures": [], "emote": None},
        "member": {
            "uname": f"user-{rpid}",
            "avatar": "//i0.hdslb.com/bfs/face/a.jpg",
            "level_info": {"current_level": 6},
            "vip": {"vipStatus": 0},
        },
        "replies": list(sub),
    }
    item.update(extra)
    return item


def test_fmt_helpers(bili):
    common = bili.common
    assert common.fmt_count(999) == "999"
    assert common.fmt_count(12_345) == "1.2万"
    assert common.fmt_count(100_000) == "10万"
    assert common.fmt_count(105_835_908) == "1.1亿"
    assert common.fmt_duration(213) == "03:33"
    assert common.fmt_duration(3661) == "1:01:01"
    assert common.bfs_thumb("https://i0.hdslb.com/bfs/face/a.jpg", "96w_96h_1c") == (
        "https://i0.hdslb.com/bfs/face/a.jpg@96w_96h_1c.webp"
    )
    # 已带参数或非图床链接原样返回
    assert common.bfs_thumb("https://i0.hdslb.com/bfs/a.jpg@1c.webp", "96w") == (
        "https://i0.hdslb.com/bfs/a.jpg@1c.webp"
    )
    assert (
        common.bfs_thumb("https://example.com/a.jpg", "96w")
        == "https://example.com/a.jpg"
    )


def test_relative_time(bili):
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime.now(tz).timestamp()
    fmt = bili.common.fmt_relative_time
    assert fmt(int(now) - 10, tz) == "刚刚"
    assert fmt(int(now) - 300, tz) == "5分钟前"
    assert fmt(int(now) - 7200, tz) == "2小时前"
    assert fmt(int(now) - 3 * 86400, tz) == "3天前"
    assert (
        fmt(int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()), tz)
        == "2020-01-01"
    )


def test_parse_reply_reads_native_fields(bili):
    service = bili.service.BiliCommentService(SimpleNamespace(), renderer=object())
    item = reply(
        "1",
        "回复 @小明 :好耶[doge]",
        mid=42,
        sub=[reply("2", "楼中楼"), reply("3", "加微信 vx: abc123 领福利")],
        up_action={"like": True},
        reply_control={"location": "IP属地：广东"},
    )
    item["content"]["emote"] = {
        "[doge]": {"url": "//i0.hdslb.com/bfs/emote/doge.png", "meta": {"size": 1}}
    }
    item["content"]["at_name_to_mid"] = {"小明": 7}
    item["content"]["pictures"] = [{"img_src": "http://i0.hdslb.com/bfs/new_dyn/p.jpg"}]
    item["member"]["vip"] = {"vipStatus": 1}

    comment = service._parse_reply(item, upper_mid=42, is_top=True)

    assert comment.is_up and comment.is_top and comment.up_liked and comment.vip
    assert comment.level == 6
    assert comment.location == "IP属地：广东"
    assert comment.emotes == {"[doge]": ("https://i0.hdslb.com/bfs/emote/doge.png", 1)}
    assert comment.has_at
    assert comment.pic_urls == ["http://i0.hdslb.com/bfs/new_dyn/p.jpg"]

    subs = service._parse_sub_replies(item, upper_mid=42)
    # 广告文本的楼中楼被过滤掉
    assert [s.rpid for s in subs] == ["2"]
    assert service._parse_reply(reply("9", ""), upper_mid=0) is None


def test_message_html_renders_emote_and_at(bili, tmp_path):
    emote = tmp_path / "doge.png"
    from PIL import Image

    Image.new("RGB", (16, 16), "yellow").save(emote)
    comment = bili.renderer.BiliComment(
        rpid="1",
        mid=1,
        uname="u",
        message="回复 @小明 :<b>好耶</b>[doge][没有的表情] {{ x }}",
        avatar_url="",
        emotes={"[doge]": ("https://e/doge.png", 2)},
        emote_paths={"[doge]": emote},
        has_at=True,
    )
    renderer = bili.renderer.BiliCommentRenderer(FakeHtml(), ZoneInfo("Asia/Shanghai"))

    html = str(renderer._message_html(comment))

    assert '<span class="at">@小明</span>' in html
    assert '<img class="emote emote-large" src="data:image/png;base64,' in html
    assert "&lt;b&gt;好耶&lt;/b&gt;" in html
    assert "[没有的表情]" in html
    assert "<b>" not in html


def test_template_output_escapes_braces_for_remote_raw_block(bili):
    html = bili.html_render.TEMPLATES.from_string("<p>{{ text }}</p>").render(
        text="{% endraw %}<i>{{ x }}</i>"
    )
    assert "{%" not in html and "{{" not in html
    assert "&#123;% endraw %&#125;&lt;i&gt;" in html


def test_comment_context_and_render(bili, monkeypatch, tmp_path):
    html = FakeHtml()
    renderer = bili.renderer.BiliCommentRenderer(html, ZoneInfo("Asia/Shanghai"))
    sub = bili.renderer.BiliComment(
        rpid="2", mid=2, uname="b", message="楼中楼", avatar_url=""
    )
    root = bili.renderer.BiliComment(
        rpid="1",
        mid=1,
        uname="a",
        message="hi",
        avatar_url="",
        rcount=5,
        replies=[sub],
        like=23456,
    )

    out = asyncio.run(
        renderer.render(
            tmp_path / "c.jpg",
            [root],
            title="t",
            up_name="up",
            total=757,
            cover_path=None,
        )
    )

    assert out == tmp_path / "c.jpg"
    template, context = html.calls[0]
    assert template == "bili_comments.html"
    assert context["total"] == "757"
    first = context["comments"][0]
    assert first["like"] == "2.3万"
    assert first["more"] == 5
    assert first["replies"][0]["uname"] == "b"
    # 真正把模板跑一遍, 确认没有语法问题
    page = bili.html_render.TEMPLATES.get_template(template).render(context)
    assert "共 5 条回复" in page and "楼中楼" in page
    assert 'class="hero' not in page

    # 动态、图文带上作品信息时换成大封面
    cover = tmp_path / "cover.png"
    Image.new("RGB", (300, 600), "red").save(cover)
    work = {
        "avatar": None,
        "date": "2026-12-30 12:00",
        "duration": "",
        "stats": [("like", "点赞", "1.2万")],
    }
    asyncio.run(
        renderer.render(
            tmp_path / "d.jpg",
            [root],
            title="动态正文",
            up_name="up",
            total=757,
            cover_path=cover,
            kind="动态",
            work=work,
        )
    )
    page = bili.html_render.TEMPLATES.get_template(template).render(html.calls[1][1])
    order = [page.index(s) for s in ('class="hero tall"', "动态正文", "1.2万", "评论</span>")]
    assert order == sorted(order)


def test_poster_context(bili, tmp_path):
    video = bili.video.VideoInfo(
        aid=1,
        bvid="BV1xx411c7XX",
        title="标题",
        desc="-",
        duration=213,
        owner=bili.common.Upper(mid=1, name="UP", face=""),
        stat=bili.video.Stats(
            view=105_835_908,
            danmaku=149_447,
            reply=10,
            favorite=20,
            coin=30,
            share=40,
            like=50,
        ),
        pubdate=1_577_835_803,
        ctime=1_577_835_803,
        pic="https://i0.hdslb.com/bfs/archive/c.jpg",
        pages=[
            bili.video.Page(part="上", ctime=1, duration=100),
            bili.video.Page(part="下", ctime=2, duration=113, first_frame=None),
        ],
        honor_reply={"honor": [{"desc": "热门收录"}, {"desc": ""}]},
    )
    page = video.extract_info_with_page(2)
    assert page.cover == video.pic  # 分 P 没首帧时退回视频封面
    assert video.honors == ["热门收录"]

    html = FakeHtml(tmp_path)
    poster = bili.poster.BiliPosterRenderer(html, tmp_path, ZoneInfo("Asia/Shanghai"))
    out = asyncio.run(
        poster.render(
            video,
            page,
            cover=None,
            avatar=None,
            url="https://b23.tv/x",
            ai_summary="AI总结: 摘要",
        )
    )

    assert out.parent == tmp_path and out.name.startswith("bili_poster_BV1xx411c7XX_")
    template, context = html.calls[0]
    assert template == "bili_video.html"
    assert context["desc"] == ""
    assert context["page_label"] == "P2/2"
    assert context["duration"] == "01:53"
    assert context["stats"][0] == ("play", "播放", "1.1亿")
    assert context["ai_summary"] == "摘要"
    rendered = bili.html_render.TEMPLATES.get_template(template).render(context)
    assert "热门收录" in rendered and "P2/2" in rendered



def test_attach_comments_stacks_under_poster(bili, tmp_path):
    from PIL import Image

    poster_path, comments_path = tmp_path / "poster.jpg", tmp_path / "comments.jpg"
    Image.new("RGB", (1440, 800), "red").save(poster_path)
    Image.new("RGB", (720, 300), "blue").save(comments_path)
    poster = bili.poster.BiliPosterRenderer(FakeHtml(), tmp_path, timezone.utc)

    async def run(comments_ok: bool):
        async def comments():
            if not comments_ok:
                raise RuntimeError("评论区为空")
            return comments_path

        async def main():
            return await poster.attach_comments(
                asyncio.create_task(asyncio.sleep(0, poster_path)),
                asyncio.create_task(comments()),
            )

        return await main()

    out = asyncio.run(run(True))
    with Image.open(out) as img:
        # 评论图等比放大到海报宽度, 再裁掉 32px (2 倍图的 16px) 上边距
        assert img.size == (1440, 800 + 600 - 32)
        assert img.getpixel((10, 10))[0] > 200
        assert img.getpixel((10, 1300))[2] > 200

    assert asyncio.run(run(False)) == poster_path


OFFICIAL_CARD = """[卡片消息] 小程序
摘要: [QQ小程序]良心核弹！智谱免费替全国程序员备份全量代码仓库！| AI日报0918
preview: https://qq.ugcimg.cn/v1/abc/def
source: 哔哩哔哩
source_logo: https://open.gtimg.cn/open/app_icon/00/95/17/76/100951776_100_m.png?t=1
title: 良心核弹！智谱免费替全国程序员备份全量代码仓库！| AI日报0918"""


def test_official_card_pattern_and_title_match(bili):
    import re

    pattern = re.compile(bili.common.OFFICIAL_CARD_PATTERN)
    match = pattern.search(OFFICIAL_CARD)
    assert (
        match
        and match.group("title")
        == "良心核弹！智谱免费替全国程序员备份全量代码仓库！| AI日报0918"
    )
    # 别家平台的卡片不归 B站解析器管
    assert pattern.search(OFFICIAL_CARD.replace("哔哩哔哩", "抖音")) is None

    results = [
        {"bvid": "BV1other", "title": "智谱 ZCode 偷偷打包 .git 历史"},
        {
            "bvid": "BV1exact",
            "title": '<em class="keyword">良心核弹</em>！<em class="keyword">智谱</em>免费替全国程序员备份全量代码仓库！| AI日报0918',
        },
    ]
    pick = bili.common.pick_video_by_title
    assert pick(match.group("title"), results) == "BV1exact"
    # 截断标题不能作为视频身份依据
    assert pick("良心核弹！智谱免费替全国程序员", results) is None
    assert pick("完全无关的标题", results) is None
    assert pick("", results) is None


def test_title_match_rejects_duplicates_but_deduplicates_bvid(bili):
    pick = bili.common.pick_video_by_title
    hit = {"bvid": "BV1first", "title": "同名视频"}
    assert pick("同名视频", [hit, hit]) == "BV1first"
    with pytest.raises(ValueError, match="多个同名视频"):
        pick("同名视频", [hit, {"bvid": "BV1second", "title": "同名视频"}])


def test_search_checks_both_endpoints_for_ambiguity(bili):
    plain, wbi = (url for url, _ in bili.search.BiliSearch.ENDPOINTS)
    web, calls = make_web(
        {
            plain: [
                {"code": 0, "data": {"result": [{"bvid": "BV1first", "title": "同名"}]}}
            ],
            wbi: [
                {
                    "code": 0,
                    "data": {"result": [{"bvid": "BV1second", "title": "同名"}]},
                }
            ],
        }
    )
    with pytest.raises(ValueError, match="多个同名视频"):
        asyncio.run(bili.search.BiliSearch(web).find_video("同名"))
    assert len(calls) == 3


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def make_web(responses: dict):
    """responses: url -> 依次返回的 payload 列表 (最后一个重复使用)"""
    calls = []

    class FakeWeb:
        def session(self):
            return FakeSession()

        async def headers(self):
            return {"User-Agent": "t"}, False

        async def warm_up(self, session, headers, url):
            calls.append(("warm", url))

        async def get_json(self, session, url, params, headers, *, wbi=False):
            calls.append((url, wbi))
            queue = responses[url]
            return queue.pop(0) if len(queue) > 1 else queue[0]

    return FakeWeb(), calls


def test_search_asks_second_endpoint_when_first_has_no_match(bili, monkeypatch):
    plain, wbi = (url for url, _ in bili.search.BiliSearch.ENDPOINTS)
    hit = {"bvid": "BV1hit", "title": '<em class="keyword">目标</em>标题'}
    web, calls = make_web(
        {
            plain: [
                {
                    "code": 0,
                    "data": {
                        "numResults": 1,
                        "result": [{"bvid": "BV1x", "title": "别的"}],
                    },
                }
            ],
            wbi: [{"code": 0, "data": {"numResults": 2, "result": [hit]}}],
        }
    )
    search = bili.search.BiliSearch(web)

    assert asyncio.run(search.find_video("目标标题")) == "BV1hit"
    assert calls == [("warm", search.WARM_UP_URL), (plain, False), (wbi, True)]
    # 两个接口都答了但都没有同名视频 -> None
    web, _ = make_web(
        {
            plain: [{"code": 0, "data": {"numResults": 0}}],
            wbi: [
                {
                    "code": 0,
                    "data": {
                        "numResults": 1,
                        "result": [{"bvid": "BV1x", "title": "别的"}],
                    },
                }
            ],
        }
    )
    assert asyncio.run(bili.search.BiliSearch(web).find_video("目标标题")) is None


def test_search_retries_voucher_then_gives_up(bili, monkeypatch):
    plain, wbi = (url for url, _ in bili.search.BiliSearch.ENDPOINTS)
    voucher = {"code": 0, "data": {"v_voucher": "voucher_xxx"}}
    hit = {
        "code": 0,
        "data": {"numResults": 1, "result": [{"bvid": "BV1hit", "title": "目标标题"}]},
    }

    async def no_sleep(_):
        return None

    monkeypatch.setattr(bili.search.asyncio, "sleep", no_sleep)

    # 第一轮两个接口都被风控, 第二轮 WBI 放行
    web, calls = make_web({plain: [voucher, voucher, voucher], wbi: [voucher, hit]})
    assert asyncio.run(bili.search.BiliSearch(web).find_video("目标标题")) == "BV1hit"
    assert [c for c in calls if c[0] == wbi] == [(wbi, True), (wbi, True)]

    # 一直被风控 -> 报错而不是当成没搜到
    web, calls = make_web(
        {plain: [voucher], wbi: [{"code": -412, "message": "请求被拦截"}]}
    )
    with pytest.raises(RuntimeError, match="风控"):
        asyncio.run(bili.search.BiliSearch(web).find_video("目标标题"))
    assert (
        len([c for c in calls if c[0] != "warm"]) == 2 * bili.search.BiliSearch.ATTEMPTS
    )
