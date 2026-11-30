"""Looking up prompt versions on the request path (PLAN.md §12).

A version is immutable, so a pinned lookup (``version=3``) is cached for as long as
the process lives (bounded LRU). A label (``production``) is a movable pointer, so its
resolution is cached for ``label_ttl`` seconds (default 5): moving a label reaches
every gateway replica within that time, with no extra round trip per request.
"""

import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

import asyncpg
import orjson

from switchboard.prompts.template import Template, parse_template

DEFAULT_LABEL = "production"
_MAX_CACHED = 2_000


@dataclass(frozen=True, slots=True)
class PromptVersion:
    name: str
    version: int
    template: Template
    label: str | None = None  # the label it was resolved through, if any


class PromptStoreError(Exception):
    """The registry cannot be read (database down): a 503, not a 404."""


class PromptStore(Protocol):
    async def resolve(
        self, name: str, *, version: int | None = None, label: str | None = None
    ) -> PromptVersion | None:
        """Exactly one of ``version`` or ``label``. None if there is no such version."""
        ...


class _Cache:
    def __init__(self, label_ttl: float) -> None:
        self.label_ttl = label_ttl
        self.versions: OrderedDict[tuple[str, int], PromptVersion] = OrderedDict()
        self.labels: dict[tuple[str, str], tuple[float, int | None]] = {}

    def version(self, name: str, version: int) -> PromptVersion | None:
        hit = self.versions.get((name, version))
        if hit is not None:
            self.versions.move_to_end((name, version))
        return hit

    def keep(self, found: PromptVersion) -> None:
        key = (found.name, found.version)
        self.versions[key] = PromptVersion(found.name, found.version, found.template)
        self.versions.move_to_end(key)
        while len(self.versions) > _MAX_CACHED:
            self.versions.popitem(last=False)

    def label(self, name: str, label: str) -> tuple[bool, int | None]:
        hit = self.labels.get((name, label))
        if hit is None or hit[0] < time.monotonic():
            return False, None
        return True, hit[1]

    def keep_label(self, name: str, label: str, version: int | None) -> None:
        if len(self.labels) > _MAX_CACHED:
            self.labels.clear()
        self.labels[(name, label)] = (time.monotonic() + self.label_ttl, version)


class PostgresPromptStore:
    def __init__(self, pool: asyncpg.Pool[asyncpg.Record], *, label_ttl: float = 5.0) -> None:
        self._pool = pool
        self._cache = _Cache(label_ttl)

    async def resolve(
        self, name: str, *, version: int | None = None, label: str | None = None
    ) -> PromptVersion | None:
        if version is None:
            label = label or DEFAULT_LABEL
            cached, pointed = self._cache.label(name, label)
            if not cached:
                pointed = await self._fetch_label(name, label)
                self._cache.keep_label(name, label, pointed)
            if pointed is None:
                return None
            version = pointed
        found = self._cache.version(name, version)
        if found is None:
            found = await self._fetch_version(name, version)
            if found is None:
                return None
            self._cache.keep(found)
        return PromptVersion(name, found.version, found.template, label)

    async def _fetch_label(self, name: str, label: str) -> int | None:
        try:
            value: int | None = await self._pool.fetchval(
                "SELECT l.version FROM prompt_labels l JOIN prompts p ON p.id = l.prompt_id "
                "WHERE p.name = $1 AND l.label = $2",
                name,
                label,
                timeout=2,
            )
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            raise PromptStoreError(str(exc)) from None
        return value

    async def _fetch_version(self, name: str, version: int) -> PromptVersion | None:
        try:
            row = await self._pool.fetchrow(
                "SELECT v.template FROM prompt_versions v JOIN prompts p ON p.id = v.prompt_id "
                "WHERE p.name = $1 AND v.version = $2",
                name,
                version,
                timeout=2,
            )
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            raise PromptStoreError(str(exc)) from None
        if row is None:
            return None
        raw = row["template"]
        messages = orjson.loads(raw) if isinstance(raw, str | bytes) else raw
        return PromptVersion(name, version, parse_template(messages))


class MemoryPromptStore:
    """In process: tests, and gateways without a database (empty unless filled)."""

    def __init__(self) -> None:
        self.versions: dict[str, dict[int, Template]] = {}
        self.labels: dict[tuple[str, str], int] = {}

    def add(
        self, name: str, messages: list[dict[str, str]], *, labels: tuple[str, ...] = ()
    ) -> int:
        versions = self.versions.setdefault(name, {})
        number = max(versions, default=0) + 1
        versions[number] = parse_template(messages)
        for label in labels:
            self.labels[(name, label)] = number
        return number

    async def resolve(
        self, name: str, *, version: int | None = None, label: str | None = None
    ) -> PromptVersion | None:
        if version is None:
            label = label or DEFAULT_LABEL
            pointed = self.labels.get((name, label))
            if pointed is None:
                return None
            version = pointed
        template = self.versions.get(name, {}).get(version)
        if template is None:
            return None
        return PromptVersion(name, version, template, label)
