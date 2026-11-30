"""The response cache: lookup before the upstream call, store after it (PLAN.md §2, §6).

``ResponseCache.lookup`` runs after admission and returns a ``CacheLookup``:

* a **hit** carries the cached answer, which the endpoint replays instead of calling
  upstream;
* otherwise it records what the answer should be stored under (the exact key, the
  semantic query with its embedding) and whether it may be stored at all
  (``Cache-Control: no-store``). ``CacheLookup.store`` writes in the background.

Tiers run in order: exact (Redis), then semantic (pgvector) if the route has it. The
cache never fails a request: a store or embedding error counts in
``switchboard_cache_lookups_total{result="error"}`` and the request is served uncached
(status ``bypass`` if no tier could be read).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

import structlog

from switchboard.auth.context import KeyContext
from switchboard.cache.control import CacheControl
from switchboard.cache.entry import CachedAnswer, EntryError
from switchboard.cache.exact import CacheUnavailableError, ExactStore, redis_key
from switchboard.cache.keys import cache_keys, final_user_text, scope_id
from switchboard.cache.semantic import SemanticQuery, SemanticStore
from switchboard.observability.metrics import (
    CACHE_LOOKUPS,
    CACHE_SIMILARITY,
    CACHE_WRITES,
    DEGRADED,
)
from switchboard.routing.config import CachePolicy
from switchboard.routing.table import RoutePlan
from switchboard.schemas.chat import ChatRequest

_log = structlog.get_logger("switchboard.cache")
_WARN_EVERY_S = 60.0

# (embedding alias or model, text) -> vector; raises CacheUnavailableError
type Embed = Callable[[str, str], Awaitable[list[float]]]


class CacheStatus(StrEnum):
    """As ``usage_events.cache_status``."""

    MISS = "miss"
    EXACT_HIT = "exact_hit"
    SEMANTIC_HIT = "semantic_hit"
    BYPASS = "bypass"
    DISABLED = "disabled"

    @property
    def header(self) -> str | None:
        """``x-switchboard-cache``; not sent when the route has no cache."""
        return _HEADERS.get(self)

    @property
    def label(self) -> str:
        """The ``cache`` label of ``switchboard_requests_total``."""
        return "hit" if self is CacheStatus.EXACT_HIT else self.value


_HEADERS = {
    CacheStatus.MISS: "MISS",
    CacheStatus.EXACT_HIT: "HIT",
    CacheStatus.SEMANTIC_HIT: "SEMANTIC_HIT",
    CacheStatus.BYPASS: "BYPASS",
}


@dataclass(slots=True)
class CacheLookup:
    status: CacheStatus
    policy: CachePolicy | None = None
    hit: CachedAnswer | None = None
    similarity: float | None = None  # semantic hits
    write: bool = False  # store the fresh answer
    exact_key: str | None = None
    semantic: SemanticQuery | None = None
    target: str = ""  # the primary target, as stored with semantic entries
    _cache: ResponseCache | None = field(default=None, repr=False)

    @property
    def tier(self) -> str:
        return "semantic" if self.status is CacheStatus.SEMANTIC_HIT else "exact"

    @property
    def wants_answer(self) -> bool:
        """Whether the responder should collect the answer for ``store``."""
        return self.write and (self.exact_key is not None or self.semantic is not None)

    def store(self, answer: CachedAnswer) -> None:
        if self._cache is not None and self.wants_answer:
            self._cache.store(self, answer)


DISABLED = CacheLookup(CacheStatus.DISABLED)


class ResponseCache:
    def __init__(self, exact: ExactStore, semantic: SemanticStore) -> None:
        self.exact = exact
        self.semantic = semantic
        self._tasks: set[asyncio.Task[None]] = set()
        self._warned: dict[str, float] = {}

    async def lookup(
        self,
        chat: ChatRequest,
        plan: RoutePlan,
        key: KeyContext,
        control: CacheControl,
        embed: Embed,
    ) -> CacheLookup:
        policy = plan.cache
        if policy is None:
            return DISABLED
        if not control.write and not control.read:  # no-store
            return CacheLookup(CacheStatus.BYPASS, policy)
        scope = scope_id(policy.scope, team_id=key.team_id, key_id=key.key_id)
        keys = cache_keys(chat, scope, plan.primary)
        lookup = CacheLookup(
            CacheStatus.BYPASS,
            policy,
            write=control.write,
            exact_key=redis_key(scope, keys.exact) if policy.exact is not None else None,
            target=plan.primary.name,
            _cache=self,
        )
        read_any = False
        if lookup.exact_key is not None and control.read:
            hit, read = await self._exact(lookup.exact_key, control)
            read_any |= read
            if hit is not None:
                lookup.status, lookup.hit = CacheStatus.EXACT_HIT, hit
                return lookup
        semantic = policy.semantic
        if semantic is not None:
            text = final_user_text(chat)
            if text is None:
                CACHE_LOOKUPS.labels("semantic", "skipped").inc()
            else:
                query = SemanticQuery(scope, keys.context, [], semantic.threshold, control.max_age)
                hit, read = await self._semantic(lookup, query, text, control, embed)
                read_any |= read
                if hit is not None:
                    lookup.status, lookup.hit = CacheStatus.SEMANTIC_HIT, hit
                    return lookup
        if control.read and read_any:
            lookup.status = CacheStatus.MISS
        return lookup

    async def _exact(self, key: str, control: CacheControl) -> tuple[CachedAnswer | None, bool]:
        try:
            raw = await self.exact.get(key)
        except CacheUnavailableError as exc:
            self._failed("exact", "lookup", exc)
            return None, False
        if raw is None:
            CACHE_LOOKUPS.labels("exact", "miss").inc()
            return None, True
        try:
            answer = CachedAnswer.from_bytes(raw)
        except EntryError as exc:
            self._failed("exact", "decode", exc)
            return None, True
        if control.max_age is not None and answer.age() > control.max_age:
            CACHE_LOOKUPS.labels("exact", "stale").inc()
            return None, True
        CACHE_LOOKUPS.labels("exact", "hit").inc()
        return answer, True

    async def _semantic(
        self,
        lookup: CacheLookup,
        query: SemanticQuery,
        text: str,
        control: CacheControl,
        embed: Embed,
    ) -> tuple[CachedAnswer | None, bool]:
        semantic = lookup.policy.semantic if lookup.policy is not None else None
        assert semantic is not None  # noqa: S101 (the caller checked)
        try:
            async with asyncio.timeout(semantic.lookup_timeout):
                vector = await embed(semantic.embedding, text)
                if len(vector) != self.semantic.dimensions:
                    raise CacheUnavailableError(
                        f"'{semantic.embedding}' returned {len(vector)} dimensions; the "
                        f"semantic cache stores {self.semantic.dimensions}"
                    )
                query = SemanticQuery(
                    query.scope, query.context, vector, query.threshold, query.max_age
                )
                lookup.semantic = query  # a miss stores under it
                if not control.read:
                    return None, False
                found, best = await self.semantic.find(query)
        except (CacheUnavailableError, TimeoutError) as exc:
            self._failed("semantic", "lookup", exc)
            return None, False
        if best is not None:
            CACHE_SIMILARITY.observe(best)
        if found is None:
            CACHE_LOOKUPS.labels("semantic", "miss").inc()
            return None, True
        try:
            answer = CachedAnswer.from_bytes(found.value)
        except EntryError as exc:
            self._failed("semantic", "decode", exc)
            return None, True
        CACHE_LOOKUPS.labels("semantic", "hit").inc()
        lookup.similarity = found.similarity
        return answer, True

    def store(self, lookup: CacheLookup, answer: CachedAnswer) -> None:
        policy = lookup.policy
        if policy is None:
            return
        value = answer.to_bytes()
        if lookup.exact_key is not None and policy.exact is not None:
            self._background(self._store_exact(lookup.exact_key, value, policy.exact.ttl))
        if lookup.semantic is not None and policy.semantic is not None:
            work = self._store_semantic(
                lookup.semantic, lookup.target, value, answer.cost_usd, policy.semantic.ttl
            )
            self._background(work)

    async def aclose(self) -> None:
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=2.0)
        await self.semantic.aclose()

    async def _store_exact(self, key: str, value: bytes, ttl: float) -> None:
        try:
            await self.exact.set(key, value, ttl)
        except CacheUnavailableError as exc:
            CACHE_WRITES.labels("exact", "error").inc()
            self._warn("exact", "store", exc)
        else:
            CACHE_WRITES.labels("exact", "stored").inc()

    async def _store_semantic(
        self, query: SemanticQuery, target: str, value: bytes, cost: Decimal, ttl: float
    ) -> None:
        try:
            await self.semantic.add(query, target=target, value=value, cost=cost, ttl=ttl)
        except CacheUnavailableError as exc:
            CACHE_WRITES.labels("semantic", "error").inc()
            self._warn("semantic", "store", exc)
        else:
            CACHE_WRITES.labels("semantic", "stored").inc()

    def _failed(self, tier: str, what: str, exc: Exception) -> None:
        CACHE_LOOKUPS.labels(tier, "error").inc()
        DEGRADED.labels("cache").inc()
        self._warn(tier, what, exc)

    def _warn(self, tier: str, what: str, exc: Exception) -> None:
        """At most one warning per tier and operation per minute: a store that is down
        would otherwise log on every request."""
        now = time.monotonic()
        name = f"{tier}.{what}"
        if now - self._warned.get(name, -_WARN_EVERY_S) >= _WARN_EVERY_S:
            self._warned[name] = now
            detail = str(exc) or type(exc).__name__
            _log.warning("cache.degraded", tier=tier, operation=what, detail=detail)

    def _background(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
