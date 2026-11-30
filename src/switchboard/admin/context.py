"""State and helpers shared by the admin API's routes."""

import uuid
from dataclasses import dataclass
from typing import Any, cast

import asyncpg
import orjson
from fastapi import Request
from redis.asyncio import Redis

from switchboard.admin.security import SESSION_COOKIE, LoginThrottle, Session, Sessions
from switchboard.settings import Settings


class AdminError(Exception):
    def __init__(self, status: int, message: str, code: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


@dataclass(slots=True)
class AdminState:
    settings: Settings
    pool: asyncpg.Pool[asyncpg.Record]
    redis: Redis
    sessions: Sessions
    throttle: LoginThrottle
    pepper: bytes


def state(request: Request) -> AdminState:
    return cast(AdminState, request.app.state.admin)


async def current_admin(request: Request) -> Session:
    """The signed-in admin; 401 otherwise. Every route but login depends on it."""
    token = request.cookies.get(SESSION_COOKIE)
    session = await state(request).sessions.get(token) if token else None
    if session is None:
        raise AdminError(401, "Sign in to continue.", "not_authenticated")
    request.scope["state"]["log"]["admin"] = session.username
    return session


def client_address(request: Request) -> str | None:
    if state(request).settings.admin_trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else None


async def audit(
    request: Request,
    actor: str,
    action: str,
    target: str | None = None,
    **details: Any,
) -> None:
    """Append to the audit log. Called after the change it records has succeeded."""
    await state(request).pool.execute(
        "INSERT INTO audit_log (actor, action, target, details, ip) VALUES ($1, $2, $3, $4, $5)",
        actor,
        action,
        target,
        orjson.dumps(details, default=str).decode(),
        client_address(request),
    )


def parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise AdminError(404, "Not found.", "not_found") from None
