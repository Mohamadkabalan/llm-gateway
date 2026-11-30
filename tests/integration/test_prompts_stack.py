"""Phase 7 acceptance against the compose stack (`make up`, then `make test-integration`):
the prompt registry in Postgres through the admin API and the gateway, and PII redaction
on the shipped `fake-private` alias.
"""

import asyncio
import os
import time
import uuid
from typing import Any

import asyncpg
import httpx
import pytest

from tests.integration.test_accounting_stack import gateway, pg
from tests.integration.test_admin_stack import Admin, admin

pytestmark = pytest.mark.integration
__all__ = ["admin", "gateway", "pg"]  # fixtures, imported for pytest

CHAT = "/v1/chat/completions"
LABEL_TTL = 5.0  # PostgresPromptStore's label cache


def demo_key() -> str:
    secret = os.environ.get("SWITCHBOARD_DEMO_KEY")
    if not secret:
        pytest.skip("SWITCHBOARD_DEMO_KEY is not set (run via `make test-integration`)")
    return secret


def fake_url() -> str:
    return os.environ.get("SB_FAKE_URL", "http://127.0.0.1:7800")


async def last_upstream_body(path: str = CHAT) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=fake_url(), timeout=5) as fake:
        recent = (await fake.get("/_control/stats")).json()["recent"]
    return next(entry["body"] for entry in reversed(recent) if entry["path"] == path)


async def chat(gateway: str, body: dict[str, Any]) -> httpx.Response:
    async with httpx.AsyncClient(timeout=30) as http:
        return await http.post(
            f"{gateway}{CHAT}", json=body, headers={"authorization": f"Bearer {demo_key()}"}
        )


def version(text: str) -> dict[str, Any]:
    return {
        "messages": [
            {"role": "system", "content": f"{text} for {{{{product}}}}."},
            {"role": "user", "content": "{{question}}"},
        ],
        "variables": ["product", "question"],
        "note": text,
    }


async def test_versions_labels_and_rendering_through_the_stack(
    admin: Admin, gateway: str, pg: asyncpg.Connection[asyncpg.Record]
) -> None:
    name = f"it-{uuid.uuid4().hex[:10]}"
    base = f"/admin/api/prompts/{name}"
    first = await admin.send("POST", f"{base}/versions", version("v1"), expect=201)
    second = await admin.send("POST", f"{base}/versions", version("v2"), expect=201)
    assert (first["version"], second["version"]) == (1, 2)
    moved = await admin.send("PUT", f"{base}/labels/production", {"version": 1})
    assert moved["previous"] is None

    variables = {"product": "Switchboard", "question": "hi"}
    ref = {"model": "fake", "prompt_ref": {"name": name, "variables": variables}}
    assert (await chat(gateway, ref)).status_code == 200
    assert (await last_upstream_body())["messages"][0]["content"] == "v1 for Switchboard."

    # roll forward: new requests follow the label within the gateways' label cache TTL
    rolled = await admin.send("PUT", f"{base}/labels/production", {"version": 2})
    assert rolled["previous"] == 1
    deadline = time.monotonic() + LABEL_TTL + 2
    while True:
        await chat(gateway, ref)
        if (await last_upstream_body())["messages"][0]["content"] == "v2 for Switchboard.":
            break
        assert time.monotonic() < deadline, "the label move never reached the gateway"
        await asyncio.sleep(0.5)

    # a pinned request never moves
    pinned = {"model": "fake", "prompt_ref": {"name": name, "version": 1, "variables": variables}}
    assert (await chat(gateway, pinned)).status_code == 200
    assert (await last_upstream_body())["messages"][0]["content"] == "v1 for Switchboard."

    # clients can fetch the template and render it themselves
    async with httpx.AsyncClient(timeout=10) as http:
        fetched = await http.get(
            f"{gateway}/v1/prompts/{name}", headers={"authorization": f"Bearer {demo_key()}"}
        )
    assert fetched.json()["version"] == 2
    assert fetched.json()["variables"] == ["product", "question"]

    # versions are immutable in the database itself
    with pytest.raises(asyncpg.RaiseError, match="immutable"):
        await pg.execute(
            "UPDATE prompt_versions SET note = 'edited' WHERE prompt_id = "
            "(SELECT id FROM prompts WHERE name = $1)",
            name,
        )

    await asyncio.sleep(0.5)  # usage rows are written in the background
    detail = await admin.get(base)
    assert [v["version"] for v in detail["versions"]] == [2, 1]
    assert detail["labels"][0]["label"] == "production"
    assert detail["labels"][0]["version"] == 2
    assert {u["version"] for u in detail["usage"]} >= {1, 2}
    actions = [e["action"] for e in await admin.get("/admin/api/audit", limit=30)]
    assert "prompt.version" in actions
    assert "prompt.label" in actions


async def test_invalid_versions_and_labels_are_refused(admin: Admin) -> None:
    name = f"it-{uuid.uuid4().hex[:10]}"
    base = f"/admin/api/prompts/{name}"
    mismatch = {**version("x"), "variables": ["product"]}
    error = await admin.send("POST", f"{base}/versions", mismatch, expect=400)
    assert "used but not declared: question" in error["error"]["message"]
    await admin.send("POST", f"{base}/versions", version("x"), expect=201)
    error = await admin.send("PUT", f"{base}/labels/production", {"version": 9}, expect=404)
    assert "no version 9" in error["error"]["message"]
    await admin.send("PUT", f"{base}/labels/Bad Label", {"version": 1}, expect=400)
    await admin.send("POST", "/admin/api/prompts/Not-Valid!/versions", version("x"), expect=400)


async def test_missing_variables_are_a_clear_400(admin: Admin, gateway: str) -> None:
    name = f"it-{uuid.uuid4().hex[:10]}"
    await admin.send("POST", f"/admin/api/prompts/{name}/versions", version("v1"), expect=201)
    response = await chat(
        gateway,
        {
            "model": "fake",
            "prompt_ref": {"name": name, "version": 1, "variables": {"product": "x"}},
        },
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_prompt_variables"
    assert "missing: question" in error["message"]


async def test_pii_never_reaches_the_provider(gateway: str) -> None:
    response = await chat(
        gateway,
        {
            "model": "fake-private",
            "messages": [{"role": "user", "content": "I am ada@example.com, +1 415 555 2671"}],
            "fake": {"text": ["Noted, ada@ex", "ample.com."]},
        },
    )
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "Noted, [EMAIL]."
    sent = await last_upstream_body()
    assert sent["messages"][0]["content"] == "I am [EMAIL], [PHONE]"
