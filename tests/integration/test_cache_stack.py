"""Phase 5 acceptance against the compose stack (`make up`, then `make test-integration`).

The shipped aliases `fake-cached` (exact) and `fake-semantic` (exact + semantic, through
`fake-embed`) run on real Redis and real pgvector. Each test creates a fresh team, so
team-scoped entries from earlier runs never answer it. Upstream calls are counted in
the fake provider's stats.
"""

import asyncio
import os
import uuid
from typing import Any

import asyncpg
import httpx
import openai
import pytest
from redis.asyncio import Redis

from tests.integration.test_accounting_stack import (  # fixtures, re-used
    NewKey,
    gateway,
    new_key,
    pg,
    redis,
    rows,
)

pytestmark = pytest.mark.integration
__all__ = ["gateway", "new_key", "pg", "redis"]  # fixtures, imported for pytest

CHAT = "/v1/chat/completions"
FAST = {"ttft_ms": 0, "interval_ms": 0, "chunks": 4}


@pytest.fixture
def fake_url() -> str:
    return os.environ.get("SB_FAKE_URL", "http://127.0.0.1:7800")


async def upstream_calls(fake_url: str, path: str = CHAT) -> int:
    async with httpx.AsyncClient(base_url=fake_url, timeout=5) as fake:
        stats = (await fake.get("/_control/stats")).json()
    return int(stats["requests"].get(path, 0))


def payload(model: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "fake": FAST,
        **extra,
    }


async def post(gateway: str, secret: str, body: dict[str, Any], **headers: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=30) as http:
        return await http.post(
            f"{gateway}{CHAT}", json=body, headers={"authorization": f"Bearer {secret}", **headers}
        )


async def eventually(gateway: str, secret: str, body: dict[str, Any], want: str) -> httpx.Response:
    """Writes land in the background just after the response; retry briefly."""
    for _ in range(20):
        response = await post(gateway, secret, body)
        if response.headers.get("x-switchboard-cache") == want:
            return response
        await asyncio.sleep(0.1)
    raise AssertionError(f"never got {want}: {response.headers.get('x-switchboard-cache')}")


async def test_exact_miss_then_hit_streaming_and_not(
    gateway: str, new_key: NewKey, fake_url: str, pg: asyncpg.Connection[asyncpg.Record]
) -> None:
    secret, key_id = await new_key()
    text = f"exact {uuid.uuid4()}"
    first = await post(gateway, secret, payload("fake-cached", text))
    assert first.headers["x-switchboard-cache"] == "MISS"
    await asyncio.sleep(0.2)
    calls = await upstream_calls(fake_url)

    client = openai.AsyncOpenAI(base_url=f"{gateway}/v1", api_key=secret, max_retries=0)
    try:
        raw = await client.chat.completions.with_raw_response.create(
            model="fake-cached",
            messages=[{"role": "user", "content": text}],
            stream=True,
            extra_body={"fake": FAST},
        )
        streamed = ""
        async for chunk in raw.parse():
            for choice in chunk.choices:
                streamed += choice.delta.content or ""
    finally:
        await client.close()
    assert raw.headers["x-switchboard-cache"] == "HIT"
    assert streamed == first.json()["choices"][0]["message"]["content"]
    assert await upstream_calls(fake_url) == calls  # the hit never reached upstream

    found = await rows(pg, key_id, at_least=2)
    assert [r["cache_status"] for r in found] == ["miss", "exact_hit"]
    assert found[1]["cost_usd"] == 0
    assert found[1]["saved_usd"] == found[0]["cost_usd"] > 0


async def test_entry_lives_in_redis_with_a_ttl(gateway: str, new_key: NewKey, redis: Redis) -> None:
    secret, _ = await new_key()
    await post(gateway, secret, payload("fake-cached", f"ttl {uuid.uuid4()}"))
    await asyncio.sleep(0.2)
    keys = [k async for k in redis.scan_iter(match="sb:cache:t:*", count=1000)]
    assert keys
    ttls = [await redis.pttl(k) for k in keys]
    assert all(0 < ttl <= 600_000 for ttl in ttls)  # fake-cached: ttl 10m


async def test_no_cache_and_no_store(gateway: str, new_key: NewKey, fake_url: str) -> None:
    secret, _ = await new_key()
    body = payload("fake-cached", f"control {uuid.uuid4()}")
    stored = await post(gateway, secret, body, **{"cache-control": "no-store"})
    assert stored.headers["x-switchboard-cache"] == "BYPASS"
    await asyncio.sleep(0.2)
    assert (await post(gateway, secret, body)).headers["x-switchboard-cache"] == "MISS"
    await eventually(gateway, secret, body, "HIT")
    before = await upstream_calls(fake_url)
    fresh = await post(gateway, secret, body, **{"cache-control": "no-cache"})
    assert fresh.headers["x-switchboard-cache"] == "BYPASS"
    assert await upstream_calls(fake_url) == before + 1


async def test_cross_team_isolation(gateway: str, new_key: NewKey) -> None:
    alice, _ = await new_key()
    bob, _ = await new_key()  # another team
    body = payload("fake-cached", f"isolation {uuid.uuid4()}")
    await post(gateway, alice, body)
    await eventually(gateway, alice, body, "HIT")
    assert (await post(gateway, bob, body)).headers["x-switchboard-cache"] == "MISS"


async def test_semantic_hit_and_miss_around_the_threshold(
    gateway: str, new_key: NewKey, pg: asyncpg.Connection[asyncpg.Record], fake_url: str
) -> None:
    secret, key_id = await new_key()
    team_id = await pg.fetchval("SELECT team_id FROM api_keys WHERE id = $1", key_id)
    scope = f"t:{team_id}"
    topic = uuid.uuid4()
    first = await post(gateway, secret, payload("fake-semantic", f"@angle:0 {topic} weather?"))
    assert first.headers["x-switchboard-cache"] == "MISS"
    for _ in range(20):  # the row is inserted in the background
        stored = await pg.fetchval("SELECT count(*) FROM semantic_cache WHERE scope = $1", scope)
        if stored:
            break
        await asyncio.sleep(0.1)
    assert stored == 1
    dimensions = await pg.fetchval(
        "SELECT atttypmod FROM pg_attribute "
        "WHERE attrelid = 'semantic_cache'::regclass AND attname = 'embedding'"
    )
    assert dimensions == 1536

    near = await post(gateway, secret, payload("fake-semantic", f"@angle:10 {topic} forecast"))
    assert near.headers["x-switchboard-cache"] == "SEMANTIC_HIT"  # cos 10° ≈ 0.985 ≥ 0.95
    assert near.json()["choices"] == first.json()["choices"]
    far = await post(gateway, secret, payload("fake-semantic", f"@angle:30 {topic} next week"))
    assert far.headers["x-switchboard-cache"] == "MISS"  # cos 30° ≈ 0.866 < 0.95

    found = await rows(pg, key_id, at_least=3)
    assert [r["cache_status"] for r in found] == ["miss", "semantic_hit", "miss"]
    assert found[1]["saved_usd"] > 0
    for _ in range(30):  # the hit count is updated in the background
        hits = await pg.fetchval("SELECT hit_count FROM semantic_cache WHERE scope = $1", scope)
        if hits:
            break
        await asyncio.sleep(0.1)
    assert hits == 1
