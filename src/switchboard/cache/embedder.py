"""Embedding the final user turn for the semantic cache.

The call goes through the normal routing and executor, so the embedding alias gets
its own retries, fallbacks and circuit breakers. Its cost is charged to the request
(``on_usage``): a semantic lookup is not free, and the ledger says so.

Every failure (routing, the upstream call, a malformed vector) becomes a
``CacheUnavailableError``, which the cache treats as a miss.
"""

import asyncio
from collections.abc import Callable, Mapping

from switchboard.auth.context import KeyContext
from switchboard.cache.exact import CacheUnavailableError
from switchboard.providers.base import ProviderAdapter
from switchboard.providers.errors import ProviderError
from switchboard.reliability.executor import Executor, ExhaustedError, Run
from switchboard.routing.config import ModelKind
from switchboard.routing.table import ModelTarget, RouteError, RouteRequest, RoutingTable
from switchboard.schemas.embeddings import EmbeddingRequest


class Embedder:
    def __init__(
        self,
        *,
        executor: Executor,
        table: RoutingTable,
        adapters: Mapping[str, ProviderAdapter],
        key: KeyContext,
        request_id: str,
        dimensions: int,
        on_usage: Callable[[ModelTarget, int], None],
    ) -> None:
        self._executor = executor
        self._table = table
        self._adapters = adapters
        self._key = key
        self._request_id = request_id
        self._dimensions = dimensions
        self._on_usage = on_usage

    async def __call__(self, model: str, text: str) -> list[float]:
        key = self._key
        try:
            plan = self._table.plan(
                RouteRequest(
                    model=model,
                    kind=ModelKind.EMBEDDING,
                    key=key.key_name,
                    team=key.team_name,
                    tags=key.tags,
                    sticky_subject=str(key.key_id),
                    embedding_chars=len(text),
                )
            )
        except RouteError as exc:
            raise CacheUnavailableError(f"embedding route '{model}': {exc.message}") from None
        run = Run(
            plan=plan,
            request_id=self._request_id,
            scope=str(key.team_id),
            deadline=asyncio.get_running_loop().time() + plan.primary.timeouts.total,
        )
        request = EmbeddingRequest(
            model=model, input=text, dimensions=self._dimensions, encoding_format="float"
        )
        try:
            committed = await self._executor.embed(run, request, self._adapters)
        except ExhaustedError as exc:
            raise CacheUnavailableError(f"embedding '{model}': {exc.error.message}") from None
        except ProviderError as exc:
            raise CacheUnavailableError(f"embedding '{model}': {exc.message}") from None
        self._on_usage(committed.target, committed.value.prompt_tokens)
        return _vector(committed.value.body)


def _vector(body: object) -> list[float]:
    try:
        values = body["data"][0]["embedding"]  # type: ignore[index]
    except KeyError, IndexError, TypeError:
        raise CacheUnavailableError("embedding response has no data[0].embedding") from None
    if not isinstance(values, list) or not all(
        isinstance(v, int | float) and not isinstance(v, bool) for v in values
    ):
        raise CacheUnavailableError("embedding is not a list of numbers")
    return [float(v) for v in values]
