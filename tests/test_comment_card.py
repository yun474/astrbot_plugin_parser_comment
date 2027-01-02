"""通用评论卡片: 各平台字段转换、附加到解析结果、失败时不影响正文"""

from __future__ import annotations

import asyncio
import importlib
import sys
from datetime import timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from stubs import install_stubs


@pytest.fixture
def load(monkeypatch):
    install_stubs(monkeypatch)
    for name in [n for n in sys.modules if n.startswith("core.parsers.comments")]:
        monkeypatch.delitem(sys.modules, name)
    for name in ("core.html_render", "core.work_card", "core.comment_card"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return importlib.import_module


def test_weibo_comment(load):
    parse = load("core.parsers.comments.weibo").parse_comment
    c = parse(
        {
            "id": "1",
            "created_at": "Sun Dec 27 17:25:22 +0800 2026",
            "text": '好看<br/>啊<span><img alt="[笑cry]" src="//face.t.cn/a.png"/></span>',
            "source": "来自广东",
            "like_count": 3,
            "total_number": 2,
            "user": {"screen_name": "甲", "avatar_hd": "https://a/1.jpg"},
            "pic": {"url": "https://s.jpg", "large": {"url": "https://l.jpg"}},
            "comments": [
                {"id": "2", "text": "回复", "is_mblog_author": True, "user": {}}
            ],
        }
    )
    assert c["message"] == "好看\n啊[笑cry]"
    assert c["emotes"] == {"[笑cry]": "https://face.t.cn/a.png"}
    assert c["time"] == 1798363522 and c["location"] == "广东"
    assert c["picture_urls"] == ["https://l.jpg"]
    assert c["replies"][0]["author"] and c["reply_count"] == 2
    # 没有回复时接口给的是 False
    assert parse({"id": "3", "text": "x", "comments": False})["replies"] == []


def test_acfun_and_nga_markup(load):
    acfun = load("core.parsers.comments.acfun").parse_comment(
        {
            "commentId": 1,
            "content": "看[emot=acfun,1/][img=图片]https://i/1.jpg[/img]<br/>[b]好[/b]",
            "userName": "乙",
            "timestamp": 1548143378832,
            "isUp": True,
        }
    )
    assert acfun["message"] == "看[表情]\n好"
    assert acfun["picture_urls"] == ["https://i/1.jpg"]
    assert acfun["time"] == 1548143378 and acfun["author"]

    nga_parser = load("core.parsers.nga").NGAParser
    parser = object.__new__(nga_parser)
    parser.base_img_url = "https://img.nga.cn/attachments"
    parser.get_json = AsyncMock(
        return_value={
            "__T": {"authorid": 7, "replies": 99},
            "__U": {
                "7": {
                    "username": "楼主",
                    "avatar": r'{"0":"http:\/\/img.nga.cn\/a.png"}',
                }
            },
            "__R": {
                "0": {"lou": 0, "content": "正文", "pid": 0},
                "1": {"lou": 1, "content": "低赞", "pid": 1, "score": 1},
                "2": {
                    "lou": 2,
                    "pid": 2,
                    "score": 9,
                    "authorid": 7,
                    "content": "[quote]旧[/quote]高赞[s:ac:羡慕]<br/>[img]./mon/a.jpg[/img]",
                },
            },
        }
    )
    comments, total = asyncio.run(load("core.parsers.comments.nga").fetch(parser, "1"))
    assert total == 99 and [c["id"] for c in comments] == ["2", "1"]
    top = comments[0]
    assert top["message"] == "高赞[羡慕]" and top["author"]
    assert top["avatar_url"] == "http://img.nga.cn/a.png"
    assert top["picture_urls"] == ["https://img.nga.cn/attachments/mon/a.jpg"]


def test_twitter_xiaoheihe_kuaishou_zhihu(load):
    tw = load("core.parsers.comments.twitter").parse_comment(
        {
            "id": "2",
            "text": "@op nice",
            "raw_text": {"display_text_range": [4, 8]},
            "author": {"name": "A", "screen_name": "op"},
            "media": {"all": [{"type": "video", "thumbnail_url": "https://t.jpg"}]},
        },
        "op",
    )
    assert tw["message"] == "nice" and tw["author"]
    assert tw["picture_urls"] == ["https://t.jpg"]

    xhh, total = load("core.parsers.comments.xiaoheihe").parse_comments(
        {"user": {"userid": 5}, "comment_num": 8},
        [
            {
                "comment": [
                    {"commentid": 1, "text": "好[cube_开心]", "user": {"userid": 6}},
                    {"commentid": 2, "text": "谢谢", "user": {"userid": "5"}},
                ]
            },
            {"comment": []},
        ],
    )
    assert total == 8 and len(xhh) == 1
    assert xhh[0]["message"] == "好[开心]" and not xhh[0]["author"]
    assert xhh[0]["replies"][0]["author"]

    zh = load("core.parsers.comments.zhihu").parse_comment(
        {
            "id": 1,
            "content": '<p>说得对</p><a class="comment_img" href="https://p.jpg">查看图片</a>',
            "author": {"name": "丙"},
            "comment_tag": [{"type": "ip_info", "text": "北京"}],
        }
    )
    assert zh["message"] == "说得对" and zh["location"] == "北京"
    assert zh["picture_urls"] == ["https://p.jpg"]


def test_long_comment_is_compacted(load):
    make = load("core.comment_card").make_comment
    c = make(1, "", "字\n\n" * 40)
    assert c["message"].count("\n") == 11 and c["message"].endswith("…")
    assert c["name"] == "匿名用户"
    assert make(1, "a", "  ") is None


def make_service(load, tmp_path, **cfg):
    card = load("core.comment_card")
    parser = type("Parser", (), {})()
    type(parser).platform = SimpleNamespace(name="weibo", display_name="微博")
    parser.mycfg = SimpleNamespace(
        **{
            "comment_render_enable": None,
            "comment_limit": None,
            "comment_show_replies": None,
            **cfg,
        }
    )
    parser.cfg = SimpleNamespace(cache_dir=tmp_path, timezone=timezone.utc)
    parser.proxy = None
    parser.headers = {"referer": "https://weibo.com/", "cookie": "secret"}
    return card, card.CommentCardService(parser)


def test_attach_uses_result_media_as_cover_and_keeps_contents(load, tmp_path):
    async def run():
        card, service = make_service(load, tmp_path)
        data = load("core.data")
        cover = tmp_path / "a.jpg"
        cover.write_bytes(b"x")
        service._build = AsyncMock(return_value=tmp_path / "c.jpg")
        result = data.ParseResult(
            platform=service.platform,
            text="正文",
            contents=[data.TextContent("字"), data.ImageContent(cover)],
        )
        fetch = AsyncMock()
        assert service.attach(result, 1, fetch) is result
        await asyncio.sleep(0)
        kwargs = service._build.await_args.kwargs
        assert kwargs["cover"] == cover and kwargs["title"] == "正文"
        assert len(result.contents) == 2 and not result.send_groups
        assert len(result.extra_groups) == 1
        # 头像配图请求不带登录信息
        assert service.asset_headers == {"Referer": "https://weibo.com/"}

        _, off = make_service(load, tmp_path, comment_render_enable=False)
        assert not off.attach(data.ParseResult(service.platform), 1, fetch).extra_groups

    asyncio.run(run())


def test_work_header_shows_duration_date_and_nonzero_stats(load, tmp_path):
    _, service = make_service(load, tmp_path)
    data = load("core.data")
    work = load("core.work_card").build_work(
        service.parser,
        [data.VideoContent(tmp_path / "v.mp4", duration=3671.4)],
        timestamp=1798363522,
        stats=[
            ("play", "播放", 12345),
            ("like", "点赞", "100万+"),
            ("share", "分享", 0),
            ("reply", "评论", None),
        ],
    )
    assert work["duration"] == "1:01:11" and work["date"] == "2026-12-27 09:25"
    assert work["stats"] == [("play", "播放", "1.2万"), ("like", "点赞", "100万+")]

    template = load("core.html_render").TEMPLATES.get_template("comments.html")
    cover = ("data:cover", True)
    page = template.render(service.build_context("标题", "作者", cover, [], 0, work))
    assert 'class="hero tall"' in page and "1:01:11" in page and "100万+" in page
    # 已有作品卡片的平台仍是小缩略图
    page = template.render(service.build_context("标题", "作者", cover, [], 0))
    assert 'class="hero' not in page and "作者 · 微博评论区" in page


def test_comment_timeout_does_not_cancel_shared_cover_download(load, tmp_path):
    async def run():
        _, service = make_service(load, tmp_path)

        async def slow():
            await asyncio.sleep(0.05)
            return tmp_path / "missing.jpg"

        download = asyncio.create_task(slow())
        waiter = asyncio.create_task(service._load_cover(download))
        await asyncio.sleep(0.01)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        assert await download == tmp_path / "missing.jpg"

    asyncio.run(run())


def test_text_only_post_still_sends_text_before_comments(load, tmp_path):
    async def run():
        data, sender_module = load("core.data"), load("core.sender")
        sent = []
        event = SimpleNamespace(
            send=AsyncMock(side_effect=sent.append),
            chain_result=lambda chain: chain,
            get_self_id=lambda: "1",
        )
        cfg = SimpleNamespace(
            qq_official_mode=True,
            image_merge_threshold=4,
            single_heavy_render_card=False,
            forward_threshold=3,
        )
        sender = sender_module.MessageSender(cfg, None)
        image = tmp_path / "c.jpg"
        image.write_bytes(b"x")
        result = data.ParseResult(
            platform=data.Platform("weibo", "微博"),
            text="纯文字微博",
            extra_groups=[
                data.SendGroup([data.ImageContent(image)], render_card=False)
            ],
        )
        assert await sender.send_parse_result(event, result)
        assert [type(chain[0]).__name__ for chain in sent] == ["Plain", "Image"]
        assert "纯文字微博" in sent[0][0].args[0]

    asyncio.run(run())


def test_card_without_cover_is_not_cached(load, tmp_path):
    """封面偶尔下载失败时照常出图, 但下次解析要重新渲染"""

    async def run():
        card, service = make_service(load, tmp_path)
        good = tmp_path / "cover.jpg"
        load("PIL.Image").new("RGB", (16, 9)).save(good)

        async def render(_template, context, path):
            path.write_bytes(b"x" * 200)
            return path

        service.parser.html_renderer = SimpleNamespace(
            render=AsyncMock(side_effect=render)
        )

        async def broken():
            raise RuntimeError("封面下载失败")

        async def fetch():
            return [card.make_comment(1, "甲", "好")], 1

        async def once(cover):
            return await service.start(
                "1", title="t", author="a", cover=cover, fetch=fetch
            )

        draft = await once(asyncio.create_task(broken()))
        full = await once(good)
        assert draft != full
        assert await once(good) == full
        covers = [
            c.args[1]["cover"] for c in service.parser.html_renderer.render.mock_calls
        ]
        assert covers[0] is None and covers[1].startswith("data:image")
        assert len(covers) == 2

    asyncio.run(run())


def test_inline_comments_give_up_when_slow(load, tmp_path):
    async def run():
        card, service = make_service(load, tmp_path)

        async def fetch():
            return [card.make_comment(1, "甲", "好")], 5

        context = await service.inline_context(fetch)
        assert context["total"] == 5 and len(context["comments"]) == 1
        assert context["comments"][0]["segments"] == [{"text": "好"}]

        service.INLINE_TIMEOUT = 0.01
        assert await service.inline_context(lambda: asyncio.sleep(5)) is None

    asyncio.run(run())


def test_youtube_comments(load):
    module = load("core.parsers.comments.youtube")

    def entity(cid, **extra):
        return {
            "commentEntityPayload": {
                "properties": {
                    "commentId": cid,
                    "content": {"content": f"评论{cid}"},
                    "publishedTime": "7年前（修改过）",
                    "toolbarStateKey": f"state-{cid}",
                },
                "author": {"displayName": "@a", "avatarThumbnailUrl": "https://a", **extra},
                "toolbar": {"likeCountNotliked": "7.9万", "replyCount": "1,248"},
            }
        }

    comments, total = module.parse_comments(
        {
            "threads": [
                {"commentViewModel": {"commentId": "1", "pinnedText": "由频道置顶"}},
                {"commentViewModel": {"commentId": "2"}},
            ],
            "header": {
                "commentsHeaderRenderer": {
                    "countText": {"runs": [{"text": "2,464,958"}, {"text": " 条评论"}]}
                }
            },
            "mutations": [
                entity("1", isCreator=True),
                entity("2"),
                {
                    "engagementToolbarStateEntityPayload": {
                        "key": "state-2",
                        "heartState": "TOOLBAR_HEART_STATE_HEARTED",
                    }
                },
            ],
        }
    )
    assert total == 2_464_958
    first, second = comments
    assert (first["pinned"], first["author"], first["liked"]) == (True, True, False)
    assert (second["pinned"], second["author"], second["liked"]) == (False, False, True)
    assert (first["likes"], first["reply_count"]) == (79_000, 1248)
    assert first["time_text"] == "7年前（修改过）"
    assert module._count("") == 0

    # 评论关闭的视频只有一段提示文字, 没有翻页凭证
    closed = {"itemSectionRenderer": {"sectionIdentifier": module.SECTION, "contents": []}}
    assert module.section_token(closed) is None
