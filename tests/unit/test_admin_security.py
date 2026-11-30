"""Admin API security without a database (PLAN.md §11, Phase 6 acceptance):

* every admin route answers 401 without a session, and every change without the CSRF
  defences (allowed Origin, JSON content type, X-Switchboard-CSRF) is refused with 403,
  checked over every operation in the OpenAPI schema, so a new route cannot skip them;
* sessions (idle and hard expiry, logout, ending all of a user's sessions), login
  throttling and argon2id passwords.

The full flows (login, keys, revocation through the gateway, audit) run against the
compose stack in tests/integration/test_admin_stack.py.
"""

import asyncio
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import asyncpg
import fakeredis
import httpx
import pytest
from asgi_lifespan import LifespanManager

from switchboard.admin.app import admin_state_for, build_admin_api, create_admin_app
from switchboard.admin.security import (
    MAX_FAILS_PER_USER,
    LoginThrottle,
    Sessions,
    csrf_problem,
    hash_password,
    password_problem,
    verify_password,
)
from switchboard.settings import Settings

ORIGIN = "http://127.0.0.1:7081"
GOOD = {"origin": ORIGIN, "content-type": "application/json", "x-switchboard-csrf": "1"}


def settings() -> Settings:
    return Settings(metrics_port=0, admin_origins=[ORIGIN], admin_cookie_secure=False)


def operations() -> list[tuple[str, str]]:
    schema = build_admin_api(settings()).openapi()
    return [
        (method.upper(), re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path))
        for path, item in schema["paths"].items()
        for method in item
    ]


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    redis = fakeredis.FakeAsyncRedis()
    pool = cast("asyncpg.Pool[asyncpg.Record]", object())  # never reached: auth fails first
    state = admin_state_for(settings(), pool, redis, b"pepper")
    app = create_admin_app(settings(), state=state)
    async with (
        LifespanManager(app) as manager,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app), base_url="http://admin"
        ) as http,
    ):
        yield http


def test_every_operation_is_covered() -> None:
    paths = {path for _, path in operations()}
    assert len(operations()) >= 20
    assert any(p.startswith("/admin/api/keys") for p in paths)


@pytest.mark.parametrize(
    ("method", "path"), [op for op in operations() if not op[1].endswith("/auth/login")]
)
async def test_every_route_needs_a_session(
    client: httpx.AsyncClient, method: str, path: str
) -> None:
    response = await client.request(
        method, path, headers=GOOD, json={} if method != "GET" else None
    )
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "not_authenticated"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(("method", "path"), [op for op in operations() if op[0] != "GET"])
@pytest.mark.parametrize(
    "drop",
    ["origin", "x-switchboard-csrf", "content-type", "bad-origin"],
)
async def test_every_change_needs_the_csrf_defences(
    client: httpx.AsyncClient, method: str, path: str, drop: str
) -> None:
    headers = dict(GOOD)
    if drop == "bad-origin":
        headers["origin"] = "https://evil.example"
    else:
        del headers[drop]
    content: Any = b"{}" if drop != "content-type" else b"username=a&password=b"
    if drop == "content-type":
        headers["content-type"] = "application/x-www-form-urlencoded"
    response = await client.request(method, path, headers=headers, content=content)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "csrf_failed"


async def test_reads_need_no_csrf_header_but_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/admin/api/teams")
    assert response.status_code == 401


async def test_security_headers(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize(
    ("method", "content_type", "csrf", "origin", "problem"),
    [
        ("GET", None, None, None, None),
        ("POST", "application/json", "1", ORIGIN, None),
        ("POST", "application/json; charset=utf-8", "1", ORIGIN + "/", None),
        ("POST", "application/json", "1", None, "origin not allowed"),
        ("POST", "application/json", "1", "null", "origin not allowed"),
        ("POST", "application/json", None, ORIGIN, "missing x-switchboard-csrf header"),
        ("DELETE", "text/plain", "1", ORIGIN, "content type must be application/json"),
    ],
)
def test_csrf_rules(
    method: str, content_type: str | None, csrf: str | None, origin: str | None, problem: str | None
) -> None:
    assert csrf_problem(method, content_type, csrf, origin, [ORIGIN]) == problem


async def test_passwords_are_argon2id_and_unknown_users_cost_the_same() -> None:
    hashed = hash_password("correct horse battery staple")
    assert hashed.startswith("$argon2id$")
    assert await verify_password(hashed, "correct horse battery staple")
    assert not await verify_password(hashed, "wrong")
    started = time.perf_counter()
    assert not await verify_password(None, "anything")  # a dummy hash is verified
    assert time.perf_counter() - started > 0.005
    assert password_problem("short") is not None
    assert password_problem("long enough password") is None


async def test_sessions_expire_end_and_end_everywhere() -> None:
    redis = fakeredis.FakeAsyncRedis()
    sessions = Sessions(redis, idle_seconds=60, max_seconds=300)
    user = uuid.uuid4()
    a = await sessions.create(user, "ada")
    b = await sessions.create(user, "ada")
    session = await sessions.get(a)
    assert session is not None
    assert session.username == "ada"
    assert await sessions.get("not-a-session") is None
    assert not await redis.exists(f"sb:admin:session:{a}")  # stored hashed, never raw
    await sessions.end(a)
    assert await sessions.get(a) is None
    assert await sessions.get(b) is not None
    assert await sessions.end_all(user) == 2
    assert await sessions.get(b) is None


async def test_sessions_have_a_hard_limit() -> None:
    redis = fakeredis.FakeAsyncRedis()
    sessions = Sessions(redis, idle_seconds=60, max_seconds=300)
    token = await sessions.create(uuid.uuid4(), "ada")
    (key,) = [k async for k in redis.scan_iter(match="sb:admin:session:*")]
    await redis.hset(key, "created", repr(time.time() - 301))
    assert await sessions.get(token) is None


async def test_login_throttle() -> None:
    throttle = LoginThrottle(fakeredis.FakeAsyncRedis())
    for _ in range(MAX_FAILS_PER_USER - 1):
        await throttle.failed("ada", "10.0.0.1")
    assert not await throttle.blocked("ada", "10.0.0.1")
    await throttle.failed("ada", "10.0.0.2")
    assert await throttle.blocked("ada", "10.0.0.3")  # per username, from anywhere
    assert not await throttle.blocked("bob", "10.0.0.1")
    await throttle.succeeded("ada")
    assert not await throttle.blocked("ada", "10.0.0.1")


async def test_openapi_operation_ids_are_camel_case() -> None:
    schema = build_admin_api(settings()).openapi()
    ids = [op["operationId"] for item in schema["paths"].values() for op in item.values()]
    assert "listTeams" in ids
    assert "addKey" in ids
    assert all(re.fullmatch(r"[a-z][A-Za-z]+", i) for i in ids)
    await asyncio.sleep(0)


def test_committed_openapi_schema_is_current() -> None:
    """web/admin/openapi.json is what the UI's TypeScript types are generated from; it
    must match the admin API exactly (regenerate with `make admin-types`)."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    committed = json.loads(
        (Path(__file__).resolve().parents[2] / "web/admin/openapi.json").read_text()
    )
    assert committed == build_admin_api(settings()).openapi(), "run `make admin-types`"
