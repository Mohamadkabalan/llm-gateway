"""The admin API (control plane): ``switchboard serve-admin``, port 8081 (PLAN.md §11, §13).

A separate process from the gateway, in the same image, reachable only on the internal
network: browsers talk to the Next.js admin UI, whose server proxies ``/api/*`` here.
It needs Postgres (teams, keys, the ledger, admin users, the audit log) and Redis
(sessions, key invalidation, replica reports, breakers, the exact cache).

Every route except login and the health checks requires a session. Every change is
written to ``audit_log``. The OpenAPI schema is served at ``/admin/api/openapi.json``
and committed as ``web/admin/openapi.json``, from which the UI's types are generated.
"""

import contextlib
from collections.abc import AsyncIterator

import asyncpg
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from redis.asyncio import Redis
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from switchboard import __version__
from switchboard.admin import routes_auth, routes_ops, routes_prompts, routes_teams, routes_usage
from switchboard.admin.context import AdminError, AdminState
from switchboard.admin.schemas import ErrorBody
from switchboard.admin.security import CSRF_HEADER, LoginThrottle, Sessions, csrf_problem
from switchboard.api.middleware import RequestContextMiddleware
from switchboard.settings import Settings
from switchboard.storage.clients import create_pg_pool, create_redis, ping_postgres, ping_redis
from switchboard.storage.migrate import pending

_log = structlog.get_logger("switchboard.admin")
_SECURITY_HEADERS = [
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]
_ERRORS = {
    400: {"model": ErrorBody},
    401: {"model": ErrorBody},
    403: {"model": ErrorBody},
    404: {"model": ErrorBody},
    409: {"model": ErrorBody},
    429: {"model": ErrorBody},
}


def _operation_id(route: APIRoute) -> str:
    """``listTeams``-style ids, so generated TypeScript reads naturally."""
    head, *rest = route.name.split("_")
    return head + "".join(part.capitalize() for part in rest)


def build_admin_api(settings: Settings, *, state: AdminState | None = None) -> FastAPI:
    """``state`` is for tests; otherwise connections are made from ``settings``."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        admin = state
        owned = admin is None
        if admin is None:
            admin = await _connect(settings)
        app.state.admin = admin
        _log.info("admin.started", version=__version__, port=settings.admin_port)
        try:
            yield
        finally:
            if owned:
                await admin.redis.aclose()
                await admin.pool.close()

    api = FastAPI(
        title="Switchboard admin API",
        version=__version__,
        description="The control plane behind the admin UI. Session cookie auth; every "
        "change is audited. Not exposed to browsers directly.",
        lifespan=lifespan,
        openapi_url="/admin/api/openapi.json",
        docs_url=None,
        redoc_url=None,
        generate_unique_id_function=_operation_id,
        responses=_ERRORS,  # type: ignore[arg-type]
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )

    @api.exception_handler(AdminError)
    async def admin_error(_: Request, exc: AdminError) -> JSONResponse:
        body = {"error": {"message": exc.message, "code": exc.code}}
        headers = {"www-authenticate": "Cookie"} if exc.status == 401 else None
        return JSONResponse(body, status_code=exc.status, headers=headers)

    @api.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": "invalid request"}
        where = ".".join(str(p) for p in first["loc"] if p != "body")
        message = f"{where}: {first['msg']}" if where else str(first["msg"])
        return JSONResponse(
            {"error": {"message": message, "code": "invalid_request"}}, status_code=400
        )

    @api.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/ready", include_in_schema=False)
    async def ready(request: Request) -> JSONResponse:
        admin: AdminState = request.app.state.admin
        problems = []
        for name, check in (
            ("postgres", ping_postgres(admin.pool)),
            ("redis", ping_redis(admin.redis)),
        ):
            try:
                await check
            except Exception as exc:
                problems.append(f"{name}: {exc}")
        if not problems:
            async with admin.pool.acquire() as conn:
                missing = await pending(conn, settings.migrations_dir)
            if missing:
                problems.append(f"pending migrations: {', '.join(missing)}")
        status = 503 if problems else 200
        return JSONResponse(
            {"status": "ok" if not problems else "unavailable", "problems": problems}, status
        )

    for module in (routes_auth, routes_teams, routes_usage, routes_prompts, routes_ops):
        api.include_router(module.router)
    return api


def create_admin_app(settings: Settings, *, state: AdminState | None = None) -> ASGIApp:
    api = build_admin_api(settings, state=state)
    return RequestContextMiddleware(AdminGuard(api, settings.admin_origins))


class AdminGuard:
    """CSRF checks on every change, and security headers on every response."""

    def __init__(self, app: ASGIApp, origins: list[str]) -> None:
        self.app = app
        self.origins = origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        problem = csrf_problem(
            scope["method"],
            headers.get("content-type"),
            headers.get(CSRF_HEADER),
            headers.get("origin"),
            self.origins,
        )
        if problem is not None:
            response = JSONResponse(
                {"error": {"message": f"Request refused: {problem}.", "code": "csrf_failed"}},
                status_code=403,
            )
            await response(scope, receive, self._secure(send))
            return
        await self.app(scope, receive, self._secure(send))

    @staticmethod
    def _secure(send: Send) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", ()), *_SECURITY_HEADERS]}
            await send(message)

        return wrapped


async def _connect(settings: Settings) -> AdminState:
    if settings.database_url is None or settings.redis_url is None:
        raise SystemExit("the admin API needs SWITCHBOARD_DATABASE_URL and SWITCHBOARD_REDIS_URL")
    if settings.key_pepper is None:
        raise SystemExit("the admin API needs SWITCHBOARD_KEY_PEPPER to create keys")
    redis = create_redis(str(settings.redis_url))
    pool: asyncpg.Pool[asyncpg.Record] = await create_pg_pool(str(settings.database_url))
    return admin_state_for(settings, pool, redis, settings.key_pepper.get_secret_value().encode())


def admin_state_for(
    settings: Settings, pool: asyncpg.Pool[asyncpg.Record], redis: Redis, pepper: bytes
) -> AdminState:
    """An ``AdminState`` over existing connections."""
    return AdminState(
        settings=settings,
        pool=pool,
        redis=redis,
        sessions=Sessions(
            redis,
            idle_seconds=settings.admin_session_idle_seconds,
            max_seconds=settings.admin_session_max_seconds,
        ),
        throttle=LoginThrottle(redis),
        pepper=pepper,
    )
