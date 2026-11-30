"""Writing to the prompt registry: new versions and label moves (admin API, CLI).

Versions are append-only: ``create_version`` takes a row lock on the prompt, so two
concurrent saves get consecutive numbers, never the same one. The database also
refuses any UPDATE or DELETE of a version (a trigger, migration 0004). A label is a
pointer: ``set_label`` moves it to any existing version, forwards or back.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg
import orjson

from switchboard.prompts.template import Template, parse_template

NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
LABEL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")

type Conn = asyncpg.Connection[asyncpg.Record] | asyncpg.Pool[asyncpg.Record]


class PromptError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Version:
    version: int
    template: Template
    note: str | None
    created_by: str
    created_at: datetime


def check_name(name: str) -> str:
    if not NAME.match(name):
        raise PromptError(
            "prompt names are 1-64 characters: lowercase letters, digits, '.', '_', '-'"
        )
    return name


def check_label(label: str) -> str:
    if not LABEL.match(label):
        raise PromptError("labels are 1-32 characters: lowercase letters, digits, '.', '_', '-'")
    return label


async def create_version(
    pool: asyncpg.Pool[asyncpg.Record],
    name: str,
    messages: Any,
    *,
    actor: str,
    variables: list[str] | None = None,
    note: str | None = None,
    description: str | None = None,
) -> int:
    """Save a new version (creating the prompt on its first one); returns its number."""
    check_name(name)
    try:
        template = parse_template(messages, variables)
    except ValueError as exc:
        raise PromptError(str(exc)) from None
    async with pool.acquire() as conn, conn.transaction():
        prompt_id = await conn.fetchval(
            "INSERT INTO prompts (id, name, description, created_by) VALUES ($1, $2, $3, $4) "
            "ON CONFLICT (name) DO UPDATE SET description = coalesce($3, prompts.description) "
            "RETURNING id",
            uuid.uuid7(),
            name,
            description,
            actor,
        )
        await conn.execute("SELECT 1 FROM prompts WHERE id = $1 FOR UPDATE", prompt_id)
        number: int = await conn.fetchval(
            "SELECT coalesce(max(version), 0) + 1 FROM prompt_versions WHERE prompt_id = $1",
            prompt_id,
        )
        await conn.execute(
            "INSERT INTO prompt_versions (prompt_id, version, template, variables, note, "
            "created_by) VALUES ($1, $2, $3, $4, $5, $6)",
            prompt_id,
            number,
            orjson.dumps(template.to_json()).decode(),
            list(template.variables),
            note,
            actor,
        )
    return number


async def set_label(conn: Conn, name: str, label: str, version: int, *, actor: str) -> int | None:
    """Point ``label`` at ``version``; returns the version it pointed at before."""
    check_label(label)
    prompt_id = await _prompt_id(conn, name)
    exists = await conn.fetchval(
        "SELECT 1 FROM prompt_versions WHERE prompt_id = $1 AND version = $2", prompt_id, version
    )
    if not exists:
        raise PromptError(f"prompt '{name}' has no version {version}", status=404)
    previous: int | None = await conn.fetchval(
        "SELECT version FROM prompt_labels WHERE prompt_id = $1 AND label = $2", prompt_id, label
    )
    await conn.execute(
        "INSERT INTO prompt_labels (prompt_id, label, version, updated_by) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (prompt_id, label) DO UPDATE SET version = $3, updated_by = $4, "
        "updated_at = now()",
        prompt_id,
        label,
        version,
        actor,
    )
    return previous


async def delete_label(conn: Conn, name: str, label: str) -> int | None:
    prompt_id = await _prompt_id(conn, name)
    removed: int | None = await conn.fetchval(
        "DELETE FROM prompt_labels WHERE prompt_id = $1 AND label = $2 RETURNING version",
        prompt_id,
        label,
    )
    if removed is None:
        raise PromptError(f"prompt '{name}' has no label '{label}'", status=404)
    return removed


async def _prompt_id(conn: Conn, name: str) -> uuid.UUID:
    prompt_id: uuid.UUID | None = await conn.fetchval(
        "SELECT id FROM prompts WHERE name = $1", name
    )
    if prompt_id is None:
        raise PromptError(f"no prompt named '{name}'", status=404)
    return prompt_id
