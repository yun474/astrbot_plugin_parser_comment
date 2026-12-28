from ...comment_card import MAX_REPLIES, make_comment
from .._post import Part, Picture, request_json

API = "https://www.taptap.cn/webapiv2/moment-comment/v1/by-moment"
X_UA = "V=1&PN=WebApp&LANG=zh_CN&VN_CODE=93&VN=0.1.0&LOC=CN&PLT=PC"
"""网页端固定的客户端标识, 每个接口都要带"""


def image_url(image: dict | None) -> str:
    image = image or {}
    return image.get("original_url") or image.get("url") or ""


def read_nodes(nodes: list | None) -> tuple[list[Part], dict[str, str]]:
    """把富文本节点展开成文字和图片, 同时返回表情代码到图片的映射"""
    parts: list[Part] = []
    emotes: dict[str, str] = {}
    buffer: list[str] = []

    def flush() -> None:
        if text := "".join(buffer).strip():
            parts.append(text)
        buffer.clear()

    def walk(node: dict) -> None:
        kind, info = node.get("type"), node.get("info") or {}
        if kind == "image":
            if url := image_url(info.get("image") or info.get("img")):
                flush()
                parts.append(Picture(url))
            return
        children = node.get("children") or []
        if kind == "tap_emoji" and children:
            code = str(children[0].get("text") or "")
            emotes[code] = image_url(info.get("img"))
        for child in children:
            walk(child)
        if not children:
            buffer.append(str(node.get("text") or ""))
        # 段落之间换行, 行内节点 (表情、话题、链接) 不换
        if kind in ("paragraph", "heading", "list-item", "blockquote"):
            buffer.append("\n")

    for node in nodes or []:
        walk(node)
    flush()
    return parts, emotes


def parse_comment(item: dict, owner: int | None) -> dict | None:
    user = item.get("author") or {}
    parts, emotes = read_nodes((item.get("contents") or {}).get("json"))
    pictures = [p.url for p in parts if isinstance(p, Picture)]
    pictures += [image_url(i) for i in item.get("images") or []]
    replies = [
        c
        for r in (item.get("child_posts") or [])[:MAX_REPLIES]
        if (c := parse_comment(r, owner))
    ]
    return make_comment(
        item.get("id_str") or item.get("id"),
        user.get("name") or "TapTap 用户",
        "\n".join(p for p in parts if isinstance(p, str)),
        avatar=user.get("avatar") or "",
        pictures=pictures,
        likes=item.get("ups"),
        time=item.get("created_time"),
        author=bool(owner) and user.get("id") == owner,
        reply_count=item.get("comments"),
        replies=replies,
        emotes=emotes,
    )


async def fetch(parser, moment_id: str, owner: int | None) -> tuple[list[dict], int]:
    payload = await request_json(
        parser,
        API,
        params={
            "moment_id": moment_id,
            "sort": "rank",
            "order": "desc",
            "limit": "20",
            "X-UA": X_UA,
        },
    )
    data = payload.get("data") or {}
    comments = [parse_comment(item, owner) for item in data.get("list") or []]
    return [c for c in comments if c], int(data.get("total") or 0)
