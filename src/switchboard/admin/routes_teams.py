"""``/admin/api/teams`` and ``/admin/api/keys``.

Limit changes reach every gateway replica within a second: they are published on the
key-invalidation channel, which drops the cached team or key everywhere. A key's
secret is returned once, by ``POST /keys``; only its HMAC is ever stored.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Query, Request, status

from switchboard.admin.context import AdminError, audit, current_admin, parse_uuid, state
from switchboard.admin.schemas import (
    CreatedKey,
    Key,
    KeyCreate,
    KeyPatch,
    LimitsPatch,
    Team,
    TeamCreate,
)
from switchboard.admin.security import Session
from switchboard.auth.manage import LimitSettings, ManageError, create_key, create_team, revoke_key
from switchboard.auth.resolver import publish_invalidation

router = APIRouter(prefix="/admin/api", tags=["teams and keys"])
Admin = Annotated[Session, Depends(current_admin)]

LIMIT_COLUMNS = (
    "monthly_budget_usd",
    "soft_budget_usd",
    "rpm_limit",
    "tpm_limit",
    "allowed_models",
)
_TEAMS = """
SELECT t.*,
  (SELECT count(*) FROM api_keys k WHERE k.team_id = t.id AND k.status = 'active') AS keys,
  coalesce((SELECT sum(u.cost_usd) FROM usage_events u
            WHERE u.team_id = t.id AND u.created_at >= $1), 0) AS spent_usd
FROM teams t
"""
_KEYS = """
SELECT k.*, t.name AS team,
  (SELECT max(u.created_at) FROM usage_events u WHERE u.key_id = k.id) AS last_used_at,
  coalesce((SELECT sum(u.cost_usd) FROM usage_events u
            WHERE u.key_id = k.id AND u.created_at >= $1), 0) AS spent_usd
FROM api_keys k JOIN teams t ON t.id = k.team_id
"""


def month_start() -> datetime:
    return datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _team(row: asyncpg.Record) -> Team:
    budget = row["monthly_budget_usd"]
    spent = Decimal(row["spent_usd"])
    return Team(
        id=row["id"],
        name=row["name"],
        created_at=row["created_at"],
        keys=row["keys"],
        spent_usd=spent,
        utilization=float(spent / budget) if budget else None,
        **{c: row[c] for c in LIMIT_COLUMNS},
    )


def _key(row: asyncpg.Record) -> Key:
    return Key(
        id=row["id"],
        team_id=row["team_id"],
        team=row["team"],
        name=row["name"],
        prefix=row["key_prefix"],
        status=row["status"],
        tags=list(row["tags"]),
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        spent_usd=Decimal(row["spent_usd"]),
        **{c: row[c] for c in LIMIT_COLUMNS},
    )


async def _get_team(pool: asyncpg.Pool[asyncpg.Record], team_id: UUID) -> Team:
    row = await pool.fetchrow(_TEAMS + "WHERE t.id = $2", month_start(), team_id)
    if row is None:
        raise AdminError(404, "No such team.", "not_found")
    return _team(row)


async def _get_key(pool: asyncpg.Pool[asyncpg.Record], key_id: UUID) -> Key:
    row = await pool.fetchrow(_KEYS + "WHERE k.id = $2", month_start(), key_id)
    if row is None:
        raise AdminError(404, "No such key.", "not_found")
    return _key(row)


def _changes(patch: LimitsPatch, extra: tuple[str, ...] = ()) -> dict[str, Any]:
    """The columns a PATCH sets: only fields present in the body (null clears)."""
    allowed = set(LIMIT_COLUMNS) | set(extra)
    return {name: getattr(patch, name) for name in patch.model_fields_set if name in allowed}


async def _update(
    pool: asyncpg.Pool[asyncpg.Record], table: str, row_id: UUID, changes: dict[str, Any]
) -> None:
    if not changes:
        return
    columns = list(changes)  # whitelisted names (LIMIT_COLUMNS, tags), never user input
    assignments = ", ".join(f"{c} = ${i}" for i, c in enumerate(columns, start=2))
    await pool.execute(
        f"UPDATE {table} SET {assignments} WHERE id = $1",  # noqa: S608
        row_id,
        *[changes[c] for c in columns],
    )


def _limits(body: TeamCreate | KeyCreate) -> LimitSettings:
    return LimitSettings(**{c: getattr(body, c) for c in LIMIT_COLUMNS})


# --- teams -------------------------------------------------------------------------------


@router.get("/teams", response_model=list[Team])
async def list_teams(request: Request, _: Admin) -> list[Team]:
    rows = await state(request).pool.fetch(_TEAMS + "ORDER BY t.name", month_start())
    return [_team(r) for r in rows]


@router.post("/teams", response_model=Team, status_code=status.HTTP_201_CREATED)
async def add_team(body: TeamCreate, request: Request, admin: Admin) -> Team:
    pool = state(request).pool
    try:
        team_id = await create_team(pool, body.name, _limits(body))
    except ManageError as exc:
        raise AdminError(409, str(exc), "conflict") from None
    await audit(request, admin.username, "team.create", body.name, **body.model_dump())
    return await _get_team(pool, team_id)


@router.patch("/teams/{team_id}", response_model=Team)
async def update_team(team_id: str, body: LimitsPatch, request: Request, admin: Admin) -> Team:
    admin_state = state(request)
    team = await _get_team(admin_state.pool, parse_uuid(team_id))
    changes = _changes(body)
    await _update(admin_state.pool, "teams", team.id, changes)
    await publish_invalidation(admin_state.redis, team_id=team.id)
    await audit(request, admin.username, "team.update", team.name, **changes)
    return await _get_team(admin_state.pool, team.id)


# --- keys --------------------------------------------------------------------------------


@router.get("/keys", response_model=list[Key])
async def list_keys(
    request: Request,
    _: Admin,
    team_id: UUID | None = None,
    key_status: Annotated[str | None, Query(alias="status", pattern="^(active|revoked)$")] = None,
) -> list[Key]:
    where: list[str] = []
    args: list[object] = [month_start()]
    if team_id is not None:
        args.append(team_id)
        where.append(f"k.team_id = ${len(args)}")
    if key_status is not None:
        args.append(key_status)
        where.append(f"k.status = ${len(args)}")
    clause = f"WHERE {' AND '.join(where)} " if where else ""
    rows = await state(request).pool.fetch(_KEYS + clause + "ORDER BY t.name, k.name", *args)
    return [_key(r) for r in rows]


@router.post("/keys", response_model=CreatedKey, status_code=status.HTTP_201_CREATED)
async def add_key(body: KeyCreate, request: Request, admin: Admin) -> CreatedKey:
    admin_state = state(request)
    team = await _get_team(admin_state.pool, body.team_id)
    expires = None
    if body.expires_in_days is not None:
        expires = datetime.now(UTC) + timedelta(days=body.expires_in_days)
    try:
        created = await create_key(
            admin_state.pool,
            admin_state.pepper,
            team=team.name,
            name=body.name,
            limits=_limits(body),
            tags=body.tags,
            expires_at=expires,
        )
    except ManageError as exc:
        raise AdminError(409, str(exc), "conflict") from None
    assert created.secret is not None  # noqa: S101 (a new key always has one)
    await audit(
        request,
        admin.username,
        "key.create",
        f"{team.name}/{body.name}",
        key_id=created.id,
        prefix=created.prefix,
        **body.model_dump(exclude={"name", "team_id"}),
    )
    return CreatedKey(key=await _get_key(admin_state.pool, created.id), secret=created.secret)


@router.patch("/keys/{key_id}", response_model=Key)
async def update_key(key_id: str, body: KeyPatch, request: Request, admin: Admin) -> Key:
    admin_state = state(request)
    key = await _get_key(admin_state.pool, parse_uuid(key_id))
    changes = _changes(body, extra=("tags",))
    if "tags" in changes and changes["tags"] is None:
        changes["tags"] = []
    await _update(admin_state.pool, "api_keys", key.id, changes)
    key_hash = await admin_state.pool.fetchval(
        "SELECT key_hash FROM api_keys WHERE id = $1", key.id
    )
    await publish_invalidation(admin_state.redis, key_hash=bytes(key_hash))
    await audit(request, admin.username, "key.update", f"{key.team}/{key.name}", **changes)
    return await _get_key(admin_state.pool, key.id)


@router.post("/keys/{key_id}/revoke", response_model=Key)
async def revoke(key_id: str, request: Request, admin: Admin) -> Key:
    admin_state = state(request)
    key = await _get_key(admin_state.pool, parse_uuid(key_id))
    try:
        await revoke_key(admin_state.pool, admin_state.redis, key_id=key.id)
    except ManageError as exc:
        raise AdminError(404, str(exc), "not_found") from None
    await audit(request, admin.username, "key.revoke", f"{key.team}/{key.name}", prefix=key.prefix)
    return await _get_key(admin_state.pool, key.id)
