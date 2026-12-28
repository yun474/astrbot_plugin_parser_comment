"""玩家评测。评测接口在 api 域名, 与商店页分开, 商店连不上时也可能可用"""

import re

from ...comment_card import make_comment
from .._post import request_json

API = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
MOST_HELPFUL = "3"


async def query(parser, appid: str, count: int) -> dict:
    payload = await request_json(
        parser,
        API,
        params={
            "appid": appid,
            "filter": MOST_HELPFUL,
            "languages[0]": "schinese",
            "purchase_type": "0",
            "num_per_page": str(count),
        },
    )
    return payload.get("response") or {}


def rating(response: dict) -> str:
    summary = response.get("query_summary") or {}
    total = int(summary.get("total_reviews") or 0)
    if not total:
        return ""
    percent = int(summary.get("total_positive") or 0) * 100 // total
    return f"{percent}%（{total:,} 篇简体中文评测）"


def parse_comment(item: dict) -> dict | None:
    author = item.get("author") or {}
    hours = int(author.get("playtime_forever") or 0) / 60
    # 接口不返回昵称, 用是否推荐代替
    return make_comment(
        item.get("recommendationid"),
        "👍 推荐" if item.get("voted_up") else "👎 不推荐",
        re.sub(r"\[/?[a-z*][^\]\n]*\]", "", str(item.get("review") or "")),
        likes=item.get("votes_up"),
        time=item.get("timestamp_created"),
        location=f"总时长 {hours:,.1f} 小时",
        reply_count=item.get("comment_count"),
    )


async def fetch(parser, appid: str) -> tuple[list[dict], int]:
    response = await query(parser, appid, 20)
    comments = [parse_comment(item) for item in response.get("reviews") or []]
    summary = response.get("query_summary") or {}
    return [c for c in comments if c], int(summary.get("total_reviews") or 0)
