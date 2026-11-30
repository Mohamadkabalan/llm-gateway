"""Phase 6 admin API acceptance against the compose stack (`make up`, then
`make test-integration`).

The flows the admin UI depends on, through the real admin service: sign in, create a
team and a key (the secret shown once), use the key on the gateway, revoke it (rejected
within a second), read usage, view routing and replicas, reload, purge the cache, and
find every change in the audit log.
"""

import asyncio
import os
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest

from tests.integration.test_accounting_stack import gateway, pg

pytestmark = pytest.mark.integration
__all__ = ["gateway", "pg"]  # fixtures, imported for pytest

ORIGIN = "http://127.0.0.1:7081"
CHANGE = {"origin": ORIGIN, "x-switchboard-csrf": "1"}


def admin_url() -> str:
    return os.environ.get("SB_ADMIN_URL", "http://127.0.0.1:7082")


def admin_password() -> str:
    password = os.environ.get("SWITCHBOARD_ADMIN_PASSWORD")
    if not password:
        pytest.skip("SWITCHBOARD_ADMIN_PASSWORD is not set (run via `make test-integration`)")
    return password


class Admin:
    """A signed-in admin client. The session cookie is Secure, which httpx will not
    send over http, so it is passed as a header like a browser on localhost would."""

    def __init__(self, http: httpx.AsyncClient, cookie: str) -> None:
        self.http = http
        self.cookie = cookie

    def _headers(self, change: bool) -> dict[str, str]:
        headers = {"cookie": f"sb_admin_session={self.cookie}"}
        return {**headers, **CHANGE} if change else headers

    async def get(self, path: str, **params: Any) -> Any:
        response = await self.http.get(path, params=params, headers=self._headers(False))
        assert response.status_code == 200, response.text
        return response.json()

    async def send(self, method: str, path: str, body: Any = None, expect: int = 200) -> Any:
        response = await self.http.request(
            method, path, json=body if body is not None else {}, headers=self._headers(True)
        )
        assert response.status_code == expect, response.text
        return response.json()


async def sign_in(http: httpx.AsyncClient, password: str) -> httpx.Response:
    return await http.post(
        "/admin/api/auth/login", json={"username": "admin", "password": password}, headers=CHANGE
    )


@pytest.fixture
async def admin() -> AsyncIterator[Admin]:
    async with httpx.AsyncClient(base_url=admin_url(), timeout=20) as http:
        response = await sign_in(http, admin_password())
        assert response.status_code == 200, response.text
        cookie = response.cookies.get("sb_admin_session")
        assert cookie
        set_cookie = response.headers["set-cookie"].lower()
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie
        assert "secure" in set_cookie
        yield Admin(http, cookie)


async def chat(gateway: str, secret: str, text: str = "hello") -> httpx.Response:
    async with httpx.AsyncClient(timeout=30) as http:
        return await http.post(
            f"{gateway}/v1/chat/completions",
            json={"model": "fake", "messages": [{"role": "user", "content": text}]},
            headers={"authorization": f"Bearer {secret}"},
        )


async def test_team_and_key_lifecycle(
    admin: Admin, gateway: str, pg: asyncpg.Connection[asyncpg.Record]
) -> None:
    name = f"it-admin-{uuid.uuid4().hex[:8]}"
    team = await admin.send(
        "POST", "/admin/api/teams", {"name": name, "monthly_budget_usd": "25"}, expect=201
    )
    try:
        assert team["monthly_budget_usd"] == "25.0000" or float(team["monthly_budget_usd"]) == 25
        created = await admin.send(
            "POST",
            "/admin/api/keys",
            {"team_id": team["id"], "name": "svc", "rpm_limit": 100, "tags": ["it"]},
            expect=201,
        )
        secret, key = created["secret"], created["key"]
        assert secret.startswith("sb_live_")
        assert key["prefix"] in secret
        # the secret is never shown again
        listed = await admin.get("/admin/api/keys", team_id=team["id"])
        assert [k["id"] for k in listed] == [key["id"]]
        assert secret not in str(listed)

        assert (await chat(gateway, secret)).status_code == 200
        await asyncio.sleep(0.5)  # the usage row is written in the background
        listed = await admin.get("/admin/api/keys", team_id=team["id"])
        assert listed[0]["last_used_at"] is not None
        page = await admin.get("/admin/api/usage/requests", team_id=team["id"])
        assert page["rows"][0]["trace_id"]

        updated = await admin.send("PATCH", f"/admin/api/keys/{key['id']}", {"rpm_limit": None})
        assert updated["rpm_limit"] is None
        assert updated["tags"] == ["it"]

        revoked = await admin.send("POST", f"/admin/api/keys/{key['id']}/revoke")
        assert revoked["status"] == "revoked"
        started = time.monotonic()
        while (await chat(gateway, secret)).status_code != 401:
            assert time.monotonic() - started < 1.5, "revocation did not reach the gateway"
            await asyncio.sleep(0.1)

        teams = await admin.get("/admin/api/teams")
        mine = next(t for t in teams if t["id"] == team["id"])
        assert float(mine["spent_usd"]) > 0
        assert mine["utilization"] is not None

        actions = [e["action"] for e in await admin.get("/admin/api/audit", limit=20)]
        for action in ("team.create", "key.create", "key.update", "key.revoke"):
            assert action in actions
        audit = await pg.fetchrow(
            "SELECT * FROM audit_log WHERE action = 'key.create' AND target = $1", f"{name}/svc"
        )
        assert audit is not None
        assert audit["actor"] == "admin"
        assert secret not in str(dict(audit))
    finally:
        await pg.execute("DELETE FROM api_keys WHERE team_id = $1", uuid.UUID(team["id"]))
        await pg.execute("DELETE FROM teams WHERE id = $1", uuid.UUID(team["id"]))


async def test_duplicate_and_invalid_input(admin: Admin) -> None:
    error = await admin.send("POST", "/admin/api/teams", {"name": "demo"}, expect=409)
    assert error["error"]["code"] == "conflict"
    error = await admin.send("POST", "/admin/api/teams", {"name": "bad name!"}, expect=400)
    assert error["error"]["code"] == "invalid_request"
    await admin.send("PATCH", f"/admin/api/teams/{uuid.uuid4()}", {"rpm_limit": 5}, expect=404)


async def test_overview_usage_and_latency(admin: Admin) -> None:
    overview = await admin.get("/admin/api/overview")
    assert overview["requests"] > 0
    assert any(t["team"] == "demo" for t in overview["teams"])
    daily = await admin.get("/admin/api/usage/daily", days=7, by="model")
    assert daily
    assert {"day", "group", "spent_usd", "requests"} <= set(daily[0])
    latency = await admin.get("/admin/api/usage/latency", days=7)
    assert any(row["model"] == "fake/fake-chat" for row in latency)
    first = await admin.get("/admin/api/usage/requests", limit=2)
    if first["next_before"]:
        second = await admin.get("/admin/api/usage/requests", limit=2, before=first["next_before"])
        assert {r["id"] for r in first["rows"]}.isdisjoint(r["id"] for r in second["rows"])


async def test_routing_view_replicas_reload_and_breakers(admin: Admin) -> None:
    view = await admin.get("/admin/api/routing")
    assert view["version"]
    assert not view["problems"]
    assert "fake-semantic" in {a["name"] for a in view["aliases"]}
    cached = next(a for a in view["aliases"] if a["name"] == "fake-cached")
    assert cached["cache"].startswith("exact")
    assert view["replicas"], "the gateway reports itself within 15 s of starting"
    assert all(r["version"] == view["version"] for r in view["replicas"])

    requested = await admin.send("POST", "/admin/api/routing/reload")
    assert requested["replicas_notified"] >= 1
    deadline = time.monotonic() + 5
    while True:
        replicas = (await admin.get("/admin/api/routing"))["replicas"]
        reloads = [r["last_reload"] for r in replicas if r["last_reload"]]
        if any(r["trigger"] == "admin" for r in reloads):
            break
        assert time.monotonic() < deadline, replicas
        await asyncio.sleep(0.2)
    assert all(r["result"] in {"unchanged", "success"} for r in reloads if r["trigger"] == "admin")

    breakers = await admin.get("/admin/api/routing/breakers")
    assert {"model", "state"} <= set(breakers[0])
    assert {b["model"] for b in breakers} >= {"fake/fake-chat"}


async def test_cache_purge(admin: Admin, gateway: str) -> None:
    secret = os.environ.get("SWITCHBOARD_DEMO_KEY")
    if not secret:
        pytest.skip("SWITCHBOARD_DEMO_KEY is not set")
    async with httpx.AsyncClient(timeout=30) as http:
        body = {
            "model": "fake-cached",
            "messages": [{"role": "user", "content": f"purge {uuid.uuid4()}"}],
        }
        headers = {"authorization": f"Bearer {secret}"}
        await http.post(f"{gateway}/v1/chat/completions", json=body, headers=headers)
        await asyncio.sleep(0.3)
        purged = await admin.send("POST", "/admin/api/cache/purge", {"tier": "exact"})
        assert purged["exact_entries"] >= 1
        again = await http.post(f"{gateway}/v1/chat/completions", json=body, headers=headers)
        assert again.headers["x-switchboard-cache"] == "MISS"


async def test_sign_in_failures_are_audited_and_throttled(
    pg: asyncpg.Connection[asyncpg.Record],
) -> None:
    username = f"nobody-{uuid.uuid4().hex[:6]}"
    async with httpx.AsyncClient(base_url=admin_url(), timeout=20) as http:
        statuses = []
        for _ in range(11):
            response = await http.post(
                "/admin/api/auth/login",
                json={"username": username, "password": "wrong-password"},
                headers=CHANGE,
            )
            statuses.append(response.status_code)
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429
    failures = await pg.fetchval(
        "SELECT count(*) FROM audit_log WHERE actor = $1 AND action = 'login.failure'", username
    )
    assert failures == 10


async def test_logout_ends_the_session_at_once(admin: Admin) -> None:
    async with httpx.AsyncClient(base_url=admin_url(), timeout=20) as http:
        response = await sign_in(http, admin_password())
        cookie = response.cookies["sb_admin_session"]
        session = Admin(http, cookie)
        assert (await session.get("/admin/api/auth/me"))["username"] == "admin"
        await session.send("POST", "/admin/api/auth/logout")
        after = await http.get(
            "/admin/api/auth/me", headers={"cookie": f"sb_admin_session={cookie}"}
        )
    assert after.status_code == 401
