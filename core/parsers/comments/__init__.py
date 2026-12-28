"""各平台取热门评论的函数, 返回 (评论列表, 评论总数), 交给 core.comment_card 出图"""

import html
import re

from bs4 import BeautifulSoup


def html_message(raw: str) -> tuple[str, dict[str, str]]:
    """把评论 HTML 转成纯文本, 表情图片换成代码并记下链接"""
    emotes: dict[str, str] = {}
    soup = BeautifulSoup(raw or "", "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for img in soup.find_all("img"):
        alt, src = str(img.get("alt") or ""), str(img.get("src") or "")
        if alt and src:
            emotes[alt] = f"https:{src}" if src.startswith("//") else src
        img.replace_with(alt)
    text = html.unescape(soup.get_text())
    return re.sub(r"\n{3,}", "\n\n", text).strip(), emotes


def by_heat(comments: list[dict | None]) -> list[dict]:
    """接口不按热度返回时, 把点赞多的排到前面; 置顶的始终在最前"""
    return sorted(
        filter(None, comments),
        key=lambda c: (c["pinned"], c["likes"]),
        reverse=True,
    )
