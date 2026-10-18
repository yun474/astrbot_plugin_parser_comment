from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

# 海外 cosov 镜像前置了 EdgeOne 安全策略，常以 HTTP 567 拦截整文件请求，放到最后兜底
_DEPRIORITIZED_HOST_KEYWORDS = ("cosov",)


def _is_deprioritized(url: str) -> bool:
    host = urlparse(url).hostname or ""
    return any(keyword in host for keyword in _DEPRIORITIZED_HOST_KEYWORDS)


def order_stream_urls(primary: str | None, backups: Iterable[str] | None) -> list[str]:
    """合并主链接和备用链接：去重并保持原顺序，cosov 镜像排到最后"""
    urls: list[str] = []
    for url in (primary, *(backups or ())):
        if isinstance(url, str) and url and url not in urls:
            urls.append(url)
    # sorted 是稳定排序，同组内保持 B站 给出的顺序
    return sorted(urls, key=_is_deprioritized)


def stream_urls_from_item(item: dict[str, Any]) -> list[str]:
    """从接口原始 dash / durl 条目里取出排好序的全部链接"""
    primary = item.get("baseUrl") or item.get("base_url") or item.get("url")
    backups = item.get("backupUrl") or item.get("backup_url")
    return order_stream_urls(primary, backups)
