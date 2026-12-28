"""B站番剧、影视的剧集信息, 只展示资料不下载正片"""

from __future__ import annotations

import re

from ...exception import ParseException
from ...utils import fmt_count
from .._post import Part, Picture, build_post, request_json

SEASON_API = "https://api.bilibili.com/pgc/view/web/season"
MEDIA_API = "https://api.bilibili.com/pgc/review/user"
KINDS = {1: "番剧", 2: "电影", 3: "纪录片", 4: "国创", 5: "电视剧", 7: "综艺"}


async def _fetch(parser, api: str, **params) -> dict:
    payload = await request_json(parser, api, params=params)
    if payload.get("code") != 0 or not payload.get("result"):
        raise ParseException("番剧不存在或已下架")
    return payload["result"]


async def parse_bangumi(parser, kind: str, number: str):
    """
    Args:
        kind: ep 单集、ss 整季、md 资料页
    """
    if kind == "md":
        media = (await _fetch(parser, MEDIA_API, media_id=number)).get("media") or {}
        if not media.get("season_id"):
            raise ParseException("番剧不存在或已下架")
        kind, number = "ss", str(media["season_id"])
    key = "ep_id" if kind == "ep" else "season_id"
    season = await _fetch(parser, SEASON_API, **{key: number})

    episode = None
    if kind == "ep":
        sections = season.get("section") or []
        episodes = [
            *(season.get("episodes") or []),
            *(e for s in sections for e in s.get("episodes") or []),
        ]
        episode = next((e for e in episodes if str(e.get("id")) == number), None)

    title = str(season.get("title") or "")
    if episode:
        name = episode.get("show_title") or episode.get("long_title") or ""
        title = f"{title} {name}".strip()
    cover = (episode or {}).get("cover") or season.get("cover")
    parts: list[Part] = []
    if cover:
        parts.append(Picture(re.sub(r"^http:", "https:", cover)))
    parts.append(describe(season))
    return build_post(
        parser,
        title=title,
        url=f"https://www.bilibili.com/bangumi/play/{kind}{number}",
        parts=parts,
        timestamp=(episode or {}).get("pub_time"),
    )


def describe(season: dict) -> str:
    rating, stat = season.get("rating") or {}, season.get("stat") or {}
    score = ""
    if rating.get("score"):
        score = f"{rating['score']}（{fmt_count(rating.get('count') or 0)}人评分）"
    facts = [
        ("类型", KINDS.get(season.get("type"), "")),
        ("评分", score),
        ("地区", " / ".join(a["name"] for a in season.get("areas") or [])),
        ("风格", " / ".join(season.get("styles") or [])),
        ("更新", (season.get("new_ep") or {}).get("desc")),
        ("播放", fmt_count(stat["views"]) if stat.get("views") else ""),
        ("追番追剧", stat.get("follow_text")),
    ]
    lines = [f"{name}：{value}" for name, value in facts if value]
    if intro := str(season.get("evaluate") or "").strip():
        lines += ["", intro]
    return "\n".join(lines)
