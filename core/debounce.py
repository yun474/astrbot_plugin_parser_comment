# debounce.py

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .config import PluginConfig


@dataclass(slots=True)
class DebounceAttempt:
    """一次解析的防抖记录，succeeded 保持 False 时离开作用域即撤销"""

    succeeded: bool = False
    resource_id: str | None = None


class Debouncer:
    """
    会话级防抖器
    - 支持 link 防抖
    - 支持 resource_id 防抖
    """

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.interval = self.cfg.debounce_interval
        self._cache: dict[str, dict[str, float]] = {}  # {session: {key: ts}}

    def _hit(self, session: str, key: str) -> bool:
        # 禁用
        if self.interval <= 0:
            return False

        now = time.time()
        bucket = self._cache.setdefault(session, {})

        # 1. 清理过期
        expire = now - self.interval
        for k, ts in list(bucket.items()):
            if ts < expire:
                bucket.pop(k, None)

        # 2. 命中判断
        if key in bucket:
            return True

        # 3. 记录
        bucket[key] = now
        return False

    def hit_link(self, session: str, link: str) -> bool:
        """基于 link 的防抖"""
        return self._hit(session, f"link:{link}")

    def hit_resource(self, session: str, resource_id: str) -> bool:
        """基于资源 ID 的防抖"""
        return self._hit(session, f"res:{resource_id}")

    @contextmanager
    def attempt(self, session: str, link: str) -> Iterator[DebounceAttempt]:
        """解析期间保留防抖记录挡住重复请求，失败后撤销，让用户可以马上重试"""
        attempt = DebounceAttempt()
        try:
            yield attempt
        finally:
            if not attempt.succeeded:
                bucket = self._cache.get(session, {})
                bucket.pop(f"link:{link}", None)
                if attempt.resource_id:
                    bucket.pop(f"res:{attempt.resource_id}", None)
