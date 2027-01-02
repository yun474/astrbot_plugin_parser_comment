"""社区和商店类平台: 米游社、TapTap、Steam、Pixiv、老福特"""

from __future__ import annotations

from urllib.parse import quote

from bs4 import BeautifulSoup

from ..parsers._post import request_json
from ..parsers.lofter import PRODUCT
from ..parsers.lofter import post_url as lofter_url
from ..parsers.miyoushe import post_url as miyoushe_url
from ..parsers.taptap import API as TAPTAP_API
from ..parsers.taptap import X_UA
from ..utils import fmt_count
from .item import SearchItem, plain

PAGE_SIZE = 20


def _miyoushe_thumb(url: str | None) -> str | None:
    """帖子图片动辄好几 MB, 列表里只要缩略图"""
    if not url or "/upload-bbs." not in url or "?" in url:
        return url
    return f"{url}?x-oss-process=image/resize,s_300/quality,q_80/format,jpg"


async def miyoushe(parser, keyword: str, page: int) -> list[SearchItem]:
    payload = await request_json(
        parser,
        "https://bbs-api.miyoushe.com/post/wapi/searchPosts",
        params={"keyword": keyword, "size": str(PAGE_SIZE), "last_id": str(page)},
    )
    items = []
    for row in (payload.get("data") or {}).get("posts") or []:
        post, stat = row.get("post") or {}, row.get("stat") or {}
        images = post.get("images") or [None]
        items.append(
            SearchItem(
                title=plain(post.get("subject")),
                url=miyoushe_url(post.get("game_id"), post.get("post_id")),
                cover=_miyoushe_thumb(post.get("cover") or images[0]),
                author=plain((row.get("user") or {}).get("nickname")),
                stats=[
                    f"{fmt_count(stat.get('view_num') or 0)}浏览",
                    f"{fmt_count(stat.get('like_num') or 0)}赞",
                ],
                timestamp=post.get("created_at"),
            )
        )
    return items


async def taptap(parser, keyword: str, page: int) -> list[SearchItem]:
    payload = await request_json(
        parser,
        f"{TAPTAP_API}/search/v2/community",
        params={
            "kw": keyword,
            "from": str((page - 1) * 10),
            "limit": "10",
            "X-UA": X_UA,
        },
    )
    items = []
    for row in (payload.get("data") or {}).get("list") or []:
        moment = row.get("moment")
        if row.get("type") != "moment" or not moment:
            continue
        sharing, stat = moment.get("sharing") or {}, moment.get("stat") or {}
        author = moment.get("author") or {}
        items.append(
            SearchItem(
                title=plain(sharing.get("title") or sharing.get("description")),
                url=f"https://www.taptap.cn/moment/{moment['id_str']}",
                cover=(sharing.get("image") or {}).get("url"),
                author=plain((author.get("user") or {}).get("name")),
                stats=[
                    f"{fmt_count(stat.get('pv_total') or 0)}浏览",
                    f"{fmt_count(stat.get('ups') or 0)}赞",
                ],
                timestamp=moment.get("publish_time") or moment.get("created_time"),
            )
        )
    return items


async def steam(parser, keyword: str, page: int) -> list[SearchItem]:
    payload = await request_json(
        parser,
        "https://store.steampowered.com/search/results/",
        params={
            "term": keyword,
            "category1": "998",  # 只看游戏
            "l": "schinese",
            "cc": "cn",
            "infinite": "1",
            "start": str((page - 1) * PAGE_SIZE),
            "count": str(PAGE_SIZE),
        },
    )
    soup = BeautifulSoup(payload.get("results_html") or "", "html.parser")

    def text(row, selector: str) -> str:
        node = row.select_one(selector)
        return plain(node.get_text(" ", strip=True)) if node else ""

    items = []
    for row in soup.select("a.search_result_row[data-ds-appid]"):
        # 合集会带多个编号, 取第一个
        appid = str(row["data-ds-appid"]).split(",")[0]
        image = row.select_one(".search_capsule img")
        price = text(row, ".discount_final_price")
        discount = text(row, ".discount_pct")
        items.append(
            SearchItem(
                title=text(row, ".title"),
                url=f"https://store.steampowered.com/app/{appid}/",
                cover=str(image["src"]) if image and image.get("src") else None,
                author=text(row, ".search_released"),
                stats=[s for s in (price, discount) if s],
            )
        )
    return items


async def pixiv(parser, keyword: str, page: int) -> list[SearchItem]:
    body = await parser.ajax(
        f"search/artworks/{quote(keyword, safe='')}",
        word=keyword,
        order="date_d",
        mode="safe",
        p=str(page),
        s_mode="s_tag",
        type="all",
    )
    return [
        SearchItem(
            title=plain(work.get("title")),
            url=f"https://www.pixiv.net/artworks/{work['id']}",
            cover=work.get("url"),
            author=plain(work.get("userName")),
            stats=[f"{work['pageCount']}张"] if work.get("pageCount", 1) > 1 else [],
        )
        for work in (body.get("illustManga") or {}).get("data") or []
        # 列表里夹着广告位; 分级缺失的同样不展示
        if work.get("id") and work.get("xRestrict") == 0
    ]


async def lofter(parser, keyword: str, page: int) -> list[SearchItem]:
    """平台只开放按标签查找"""
    payload = await request_json(
        parser,
        "https://api.lofter.com/newapi/tagPosts.json",
        method="POST",
        data={
            "product": PRODUCT,
            "tag": keyword.lstrip("#"),
            "type": "total",
            "offset": str((page - 1) * 12),  # 每页固定 12 条
        },
    )
    items = []
    for row in (payload.get("data") or {}).get("list") or []:
        data = row.get("postData") or {}
        view, count = data.get("postView") or {}, data.get("postCount") or {}
        blog = row.get("blogInfo") or {}
        if not view.get("id") or not blog.get("blogName"):
            continue
        image = view.get("firstImage") or {}
        items.append(
            SearchItem(
                title=plain(view.get("title") or view.get("digest"))[:60] or "无标题",
                url=lofter_url(blog["blogName"], view["blogId"], view["id"]),
                cover=image.get("orign") or image.get("raw"),
                author=plain(blog.get("blogNickName")),
                stats=[f"{fmt_count(count.get('hotCount') or 0)}热度"],
                timestamp=int(view.get("publishTime") or 0) // 1000 or None,
            )
        )
    return items
