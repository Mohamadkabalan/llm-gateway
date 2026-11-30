"""``/admin/api/auth``: sign in, sign out, who am I."""

import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from switchboard.admin.context import (
    AdminError,
    audit,
    client_address,
    current_admin,
    state,
)
from switchboard.admin.schemas import LoginRequest, Me, Ok
from switchboard.admin.security import SESSION_COOKIE, Session, verify_password

router = APIRouter(prefix="/admin/api/auth", tags=["auth"])


@router.post("/login", response_model=Me)
async def login(body: LoginRequest, request: Request, response: Response) -> Me:
    admin = state(request)
    username = body.username.strip().lower()
    address = client_address(request)
    if await admin.throttle.blocked(username, address):
        await audit(request, username, "login.throttled")
        raise AdminError(429, "Too many failed sign-ins. Try again later.", "too_many_attempts")
    row = await admin.pool.fetchrow(
        "SELECT id, password_hash, disabled FROM admin_users WHERE username = $1", username
    )
    ok = await verify_password(row["password_hash"] if row else None, body.password)
    if not ok or row is None or row["disabled"]:
        await admin.throttle.failed(username, address)
        await audit(request, username, "login.failure")
        raise AdminError(401, "Wrong username or password.", "invalid_credentials")
    await admin.throttle.succeeded(username)
    token = await admin.sessions.create(row["id"], username)
    await admin.pool.execute(
        "UPDATE admin_users SET last_login_at = now() WHERE id = $1", row["id"]
    )
    await audit(request, username, "login.success")
    settings = admin.settings
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.admin_session_max_seconds,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="strict",
        path="/",
    )
    return Me(username=username, session_expires_in=settings.admin_session_max_seconds)


@router.post("/logout", response_model=Ok)
async def logout(
    request: Request, response: Response, session: Annotated[Session, Depends(current_admin)]
) -> Ok:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await state(request).sessions.end(token)
    await audit(request, session.username, "logout")
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="strict")
    return Ok()


@router.get("/me", response_model=Me)
async def me(request: Request, session: Annotated[Session, Depends(current_admin)]) -> Me:
    limit = state(request).settings.admin_session_max_seconds
    remaining = int(session.created_at + limit - time.time())
    return Me(username=session.username, session_expires_in=max(0, remaining))
