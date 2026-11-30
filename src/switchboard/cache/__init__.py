"""Response caching: the exact cache (Redis) and the semantic cache (pgvector).

See ``docs/CACHING.md`` and PLAN.md §6.
"""

from switchboard.cache.control import CacheControl, parse_cache_control
from switchboard.cache.entry import CachedAnswer, answer_to_cache
from switchboard.cache.service import DISABLED, CacheLookup, CacheStatus, ResponseCache

__all__ = [
    "DISABLED",
    "CacheControl",
    "CacheLookup",
    "CacheStatus",
    "CachedAnswer",
    "ResponseCache",
    "answer_to_cache",
    "parse_cache_control",
]
