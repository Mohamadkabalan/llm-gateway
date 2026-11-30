"""Exact-cache storage: Redis, or an in-process LRU when Redis is not configured.

Keys are ``sb:cache:{scope}:{sha256}`` (PLAN.md §9.2); values are the zstd-compressed
entries from ``switchboard.cache.entry``, stored with the route's TTL. A Redis error is
raised as ``CacheUnavailableError``, and the caller treats the request as a bypass: the
cache never fails a request.
"""

import time
from collections import OrderedDict
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

KEY_PREFIX = "sb:cache:"


class CacheUnavailableError(Exception):
    pass


def redis_key(scope: str, digest: str) -> str:
    return f"{KEY_PREFIX}{scope}:{digest}"


class ExactStore(Protocol):
    async def get(self, key: str) -> bytes | None: ...

    async def set(self, key: str, value: bytes, ttl: float) -> None: ...


class RedisExactStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def get(self, key: str) -> bytes | None:
        try:
            value = await self._redis.get(key)
        except (RedisError, OSError) as exc:
            raise CacheUnavailableError(f"{type(exc).__name__}: {exc}") from None
        if value is None:
            return None
        return value.encode() if isinstance(value, str) else bytes(value)

    async def set(self, key: str, value: bytes, ttl: float) -> None:
        try:
            await self._redis.set(key, value, px=max(1, round(ttl * 1000)))
        except (RedisError, OSError) as exc:
            raise CacheUnavailableError(f"{type(exc).__name__}: {exc}") from None


class MemoryExactStore:
    """Per process: correct for one replica, a lower hit rate with several."""

    def __init__(self, *, max_entries: int = 10_000) -> None:
        self._max = max_entries
        self._entries: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    async def get(self, key: str) -> bytes | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry[0] < time.monotonic():
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return entry[1]

    async def set(self, key: str, value: bytes, ttl: float) -> None:
        self._entries[key] = (time.monotonic() + ttl, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)
