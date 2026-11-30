"""Semantic-cache storage: pgvector in Postgres, or an in-memory store (ADR-0007).

An entry is found only if its scope and context fingerprint match exactly and its
embedding is within the route's cosine-similarity threshold of the request's final user
turn (PLAN.md §6). The fingerprint filter is applied inside the vector search: the HNSW
index runs with pgvector's iterative scans (``hnsw.iterative_scan = relaxed_order``,
pgvector 0.8.0 and later), so a selective filter still finds the nearest matching rows
instead of an empty page of nearest non-matching ones. Relaxed order can return rows
slightly out of order, so the few nearest are re-sorted in a materialized CTE, as the
pgvector README recommends.

Expired rows are invisible to lookups and deleted in the background.
"""

import asyncio
import contextlib
import math
import time
from collections import OrderedDict
from collections.abc import Coroutine
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

import asyncpg
import orjson
import structlog

from switchboard.cache.exact import CacheUnavailableError

_log = structlog.get_logger("switchboard.cache.semantic")
_PURGE_EVERY_S = 300.0
_PURGE_BATCH = 5000
_DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError)

_FIND = """
WITH nearest AS MATERIALIZED (
  SELECT id, response, embedding <=> $3::vector AS distance
  FROM semantic_cache
  WHERE scope = $1 AND context_fp = $2 AND expires_at > now()
    AND ($4::float8 IS NULL OR created_at >= now() - make_interval(secs => $4::float8))
  ORDER BY distance
  LIMIT 4  -- nearest rows under relaxed ordering, re-sorted below
)
SELECT id, response, distance FROM nearest ORDER BY distance + 0 LIMIT 1
"""
_INSERT = """
INSERT INTO semantic_cache (scope, context_fp, target, embedding, response, cost_usd, expires_at)
VALUES ($1, $2, $3, $4::vector, $5, $6, now() + make_interval(secs => $7::float8))
"""
_PURGE = """
DELETE FROM semantic_cache
WHERE id IN (SELECT id FROM semantic_cache WHERE expires_at < now() LIMIT $1)
"""
_DIMENSIONS = """
SELECT atttypmod FROM pg_attribute
WHERE attrelid = 'semantic_cache'::regclass AND attname = 'embedding'
"""


@dataclass(frozen=True, slots=True)
class SemanticHit:
    value: bytes
    similarity: float


@dataclass(frozen=True, slots=True)
class SemanticQuery:
    scope: str
    context: bytes
    vector: list[float]
    threshold: float
    max_age: float | None = None


class SemanticStore(Protocol):
    @property
    def dimensions(self) -> int: ...

    async def find(self, query: SemanticQuery) -> tuple[SemanticHit | None, float | None]:
        """The best entry at or above the threshold (or None), and the best similarity
        seen, for the similarity histogram. Raises ``CacheUnavailableError``."""
        ...

    async def add(
        self, query: SemanticQuery, *, target: str, value: bytes, cost: Decimal, ttl: float
    ) -> None: ...

    async def aclose(self) -> None: ...


class PostgresSemanticStore:
    def __init__(self, pool: asyncpg.Pool[asyncpg.Record], *, dimensions: int) -> None:
        self._pool = pool
        self._dimensions = dimensions
        self._checked = False
        self._mismatch: str | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._purger: asyncio.Task[None] | None = None

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def start(self) -> None:
        self._purger = asyncio.create_task(self._purge_loop())

    async def find(self, query: SemanticQuery) -> tuple[SemanticHit | None, float | None]:
        await self._check()
        try:
            async with self._pool.acquire(timeout=1) as conn, conn.transaction():
                await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
                row = await conn.fetchrow(
                    _FIND, query.scope, query.context, _vector(query.vector), query.max_age
                )
        except _DB_ERRORS as exc:
            raise CacheUnavailableError(f"{type(exc).__name__}: {exc}") from None
        if row is None:
            return None, None
        similarity = 1.0 - float(row["distance"])
        if similarity < query.threshold:
            return None, similarity
        self._background(self._count_hit(int(row["id"])))
        return SemanticHit(bytes(row["response"]), similarity), similarity

    async def add(
        self, query: SemanticQuery, *, target: str, value: bytes, cost: Decimal, ttl: float
    ) -> None:
        await self._check()
        try:
            await self._pool.execute(
                _INSERT,
                query.scope,
                query.context,
                target,
                _vector(query.vector),
                value,
                cost,
                ttl,
                timeout=2,
            )
        except _DB_ERRORS as exc:
            raise CacheUnavailableError(f"{type(exc).__name__}: {exc}") from None

    async def aclose(self) -> None:
        if self._purger is not None:
            self._purger.cancel()
            await asyncio.wait({self._purger})
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=2.0)

    async def _check(self) -> None:
        """The table's vector size must match the configured one; checked once."""
        if self._mismatch is not None:
            raise CacheUnavailableError(self._mismatch)
        if self._checked:
            return
        try:
            typmod = await self._pool.fetchval(_DIMENSIONS, timeout=2)
        except _DB_ERRORS as exc:
            raise CacheUnavailableError(f"{type(exc).__name__}: {exc}") from None
        self._checked = True
        if typmod != self._dimensions:
            self._mismatch = (
                f"semantic_cache.embedding has {typmod} dimensions but "
                f"SWITCHBOARD_SEMANTIC_CACHE_DIMENSIONS is {self._dimensions}; run "
                "`switchboard semantic-cache reset` to recreate the table"
            )
            _log.error("cache.semantic_dimensions_mismatch", detail=self._mismatch)
            raise CacheUnavailableError(self._mismatch)

    async def _count_hit(self, row_id: int) -> None:
        with contextlib.suppress(*_DB_ERRORS):  # a statistic; losing one is fine
            await self._pool.execute(
                "UPDATE semantic_cache SET hit_count = hit_count + 1 WHERE id = $1",
                row_id,
                timeout=2,
            )

    async def _purge_loop(self) -> None:
        while True:
            await asyncio.sleep(_PURGE_EVERY_S)
            try:
                await self._pool.execute(_PURGE, _PURGE_BATCH, timeout=30)
            except _DB_ERRORS as exc:
                _log.warning("cache.semantic_purge_failed", detail=str(exc))

    def _background(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class MemorySemanticStore:
    """Brute-force cosine search in process (tests, and gateways without Postgres)."""

    def __init__(self, *, dimensions: int, max_entries: int = 10_000) -> None:
        self._dimensions = dimensions
        self._max = max_entries
        # (scope, context) -> entries; the outer dict is kept in LRU order
        self._groups: OrderedDict[tuple[str, bytes], list[_MemoryEntry]] = OrderedDict()
        self._count = 0

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def find(self, query: SemanticQuery) -> tuple[SemanticHit | None, float | None]:
        group = self._groups.get((query.scope, query.context))
        if not group:
            return None, None
        now = time.time()
        best: _MemoryEntry | None = None
        best_similarity = -2.0
        for entry in group:
            if entry.expires_at <= now:
                continue
            if query.max_age is not None and now - entry.created_at > query.max_age:
                continue
            similarity = _cosine(entry.vector, query.vector)
            if similarity > best_similarity:
                best, best_similarity = entry, similarity
        if best is None:
            return None, None
        if best_similarity < query.threshold:
            return None, best_similarity
        return SemanticHit(best.value, best_similarity), best_similarity

    async def add(
        self, query: SemanticQuery, *, target: str, value: bytes, cost: Decimal, ttl: float
    ) -> None:
        group_key = (query.scope, query.context)
        now = time.time()
        old = self._groups.pop(group_key, [])
        group = [e for e in old if e.expires_at > now]
        group.append(_MemoryEntry(query.vector, value, now, now + ttl))
        self._groups[group_key] = group
        self._count += len(group) - len(old)
        while self._count > self._max and self._groups:
            _, dropped = self._groups.popitem(last=False)
            self._count -= len(dropped)

    async def aclose(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _MemoryEntry:
    vector: list[float]
    value: bytes
    created_at: float
    expires_at: float


def _cosine(a: list[float], b: list[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(math.fsum(x * x for x in a)) * math.sqrt(math.fsum(y * y for y in b))
    return dot / norm if norm else 0.0


def _vector(values: list[float]) -> str:
    """pgvector's text input format, ``[1.0,2.0,3.0]``."""
    return orjson.dumps(values).decode()
