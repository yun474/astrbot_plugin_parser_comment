"""抖音直播间预览, 数据取自公开网页"""

from __future__ import annotations

import json
import re

from ...exception import ParseException
from .._post import Part, Picture, build_post

STATUS = {2: "🔴 直播中", 4: "已结束"}
_CHUNK = re.compile(r"self\.__(?:rsc|pace)_f\.push\((\[.*?\])\)\s*</script>", re.DOTALL)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


async def _page(parser, url: str) -> str:
    async with parser.session.get(url, headers=_HEADERS) as resp:
        if resp.status >= 400:
            raise ParseException(f"直播间打不开，HTTP {resp.status}")
        return await resp.text(errors="replace")


async def parse_shared_live(parser, room_id: str):
    """App 分享的链接带的是场次编号, 换成固定的房间号再解析"""
    page = await _page(
        parser, f"https://webcast.amemv.com/douyin/webcast/reflow/{room_id}"
    )
    matched = re.search(r'web_?rid\\*":\\*"(\d+)', page, re.IGNORECASE)
    if matched is None:
        raise ParseException("直播已结束或链接已失效")
    return await parse_live(parser, matched[1])


async def parse_live(parser, web_rid: str):
    url = f"https://live.douyin.com/{web_rid}"
    info = read_room(await _page(parser, url))
    room, anchor = info.get("room") or {}, info.get("anchor") or {}
    if not room and not anchor:
        raise ParseException("直播间不存在，或当前没有直播")

    name = str(anchor.get("nickname") or "")
    status = STATUS.get(room.get("status"), "未开播")
    lines = [f"状态：{status}"]
    if room.get("status") == 2:
        viewers = (room.get("room_view_stats") or {}).get("display_long")
        if viewers := viewers or room.get("user_count_str"):
            lines.append(f"人气：{viewers}")
    covers = (room.get("cover") or {}).get("url_list") or []
    parts: list[Part] = [Picture(covers[0], tuple(covers[1:]))] if covers else []
    parts.append("\n".join(lines))
    return build_post(
        parser,
        title=str(room.get("title") or f"{name}的直播间"),
        url=url,
        parts=parts,
        author=name,
        avatar=next(
            iter((anchor.get("avatar_thumb") or {}).get("url_list") or []), None
        ),
    )


def read_room(page: str) -> dict:
    """网页把数据拆成多段字符串推给前端, 拼回去后找到带主播信息的 roomInfo"""
    chunks = []
    for raw in _CHUNK.findall(page):
        try:
            chunks += [part for part in json.loads(raw) if isinstance(part, str)]
        except ValueError:
            continue
    text = "".join(chunks)
    decoder = json.JSONDecoder()
    for matched in re.finditer(r'"roomInfo":(?=\{)', text):
        try:
            info, _ = decoder.raw_decode(text, matched.end())
        except ValueError:
            continue
        # 页面里还有一份空的默认值
        if info.get("room") or info.get("anchor"):
            return info
    return {}
