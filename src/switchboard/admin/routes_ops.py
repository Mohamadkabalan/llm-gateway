"""``/admin/api/routing``, ``/cache``, ``/audit``: the live routing config and operations.

The routing view is read-only (config lives in git). It shows the file on disk with
its validation result, the resolved aliases and rules, and what every gateway replica
reports it is running (``sb:replica:*``), including its last reload and any errors.
``POST /routing/reload`` asks every replica to reload over Redis pub/sub.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import orjson
from fastapi import APIRouter, Depends, Query, Request

from switchboard.admin.context import AdminError, audit, current_admin, state
from switchboard.admin.schemas import (
    AliasView,
    AuditEntry,
    BreakerView,
    CachePurge,
    CachePurged,
    ReloadRequested,
    ReloadView,
    ReplicaView,
    RoutingView,
    RuleView,
    UiConfig,
)
from switchboard.admin.security import Session
from switchboard.cache.exact import KEY_PREFIX as CACHE_PREFIX
from switchboard.reliability.breaker import redis_key
from switchboard.reload import CONFIG_CHANNEL, REPLICA_PREFIX
from switchboard.routing import ConfigError, load_routing_config
from switchboard.routing.config import CachePolicy, RouteSpec

router = APIRouter(prefix="/admin/api", tags=["operations"])
Admin = Annotated[Session, Depends(current_admin)]
_SCAN_BATCH = 1000
_STATES: dict[str, Literal["closed", "half_open", "open"]] = {
    "closed": "closed",
    "half_open": "half_open",
    "open": "open",
}


class _AnyEnv(Mapping[str, str]):
    """Every variable "set": the admin process has no provider keys, and the view is
    about structure. Which providers are actually disabled comes from the replicas."""

    def __getitem__(self, key: str) -> str:
        return "set"

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


def _cache_summary(cache: CachePolicy | None) -> str | None:
    if cache is None or not cache.enabled:
        return None
    parts = []
    if cache.exact is not None:
        parts.append(f"exact {cache.exact.ttl:g}s")
    if cache.semantic is not None:
        parts.append(f"semantic ≥{cache.semantic.threshold:g} via {cache.semantic.embedding}")
    return ", ".join(parts) + (f" ({cache.scope.value} scope)")


def _alias(name: str, route: RouteSpec, description: str | None) -> AliasView:
    return AliasView(
        name=name,
        description=description,
        targets=[t.model for t in route.targets],
        weights=[t.weight for t in route.targets],
        fallbacks=list(route.fallbacks),
        sticky=route.sticky.value,
        hedge_after_s=route.hedge.after if route.hedge else None,
        cache=_cache_summary(route.cache),
    )


def _when(at: float) -> datetime:
    return datetime.fromtimestamp(at, UTC)


@router.get("/routing", response_model=RoutingView)
async def routing(request: Request, _: Admin) -> RoutingView:
    admin = state(request)
    path = admin.settings.routing_config
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AdminError(503, f"cannot read {path}: {exc}", "config_unreadable") from None
    aliases: list[AliasView] = []
    rules: list[RuleView] = []
    models: list[str] = []
    problems: list[str] = []
    version = None
    try:
        loaded = load_routing_config(path, env=_AnyEnv())
    except ConfigError as exc:
        problems = [str(issue) for issue in exc.issues]
    else:
        config = loaded.config
        version = loaded.version
        aliases = [_alias(n, a, a.description) for n, a in config.aliases.items()]
        rules = [
            RuleView(
                name=rule.name,
                when=rule.when.model_dump(mode="json", exclude_none=True),
                use=rule.use.model_dump(mode="json", exclude_none=True),
            )
            for rule in config.rules
        ]
        models = list(config.models)
    return RoutingView(
        source=str(path),
        version=version,
        yaml=text,
        problems=problems,
        aliases=aliases,
        rules=rules,
        models=models,
        replicas=await _replicas(request),
    )


async def _replicas(request: Request) -> list[ReplicaView]:
    redis = state(request).redis
    keys = [k async for k in redis.scan_iter(match=REPLICA_PREFIX + "*", count=_SCAN_BATCH)]
    values = await redis.mget(keys) if keys else []
    replicas = []
    for raw in values:
        if raw is None:
            continue
        report: dict[str, Any] = orjson.loads(raw)
        last = report.get("last_reload")
        replicas.append(
            ReplicaView(
                replica=report["replica"],
                version=report["version"],
                pricing_version=report.get("pricing_version"),
                providers=report.get("providers", []),
                disabled_providers=report.get("disabled_providers", []),
                started_at=_when(report["started_at"]),
                reported_at=_when(report["reported_at"]),
                last_reload=None
                if last is None
                else ReloadView(
                    trigger=last["trigger"],
                    result=last["result"],
                    at=_when(last["at"]),
                    problems=last.get("problems", []),
                ),
            )
        )
    return sorted(replicas, key=lambda r: r.replica)


@router.get("/routing/breakers", response_model=list[BreakerView])
async def breakers(request: Request, _: Admin) -> list[BreakerView]:
    """Every configured model's circuit breaker, as shared in Redis."""
    admin = state(request)
    try:
        names = list(
            load_routing_config(admin.settings.routing_config, env=_AnyEnv()).config.models
        )
    except ConfigError:
        names = []
    views = []
    async with admin.redis.pipeline(transaction=False) as pipe:
        for name in names:
            pipe.hmget(redis_key(name), "st", "ou", "cd")
        replies = await pipe.execute() if names else []
    for name, (st, ou, cd) in zip(names, replies, strict=True):
        raw = (st.decode() if isinstance(st, bytes) else st) or "closed"
        current = _STATES.get(raw, "closed")
        views.append(
            BreakerView(
                model=name,
                state=current,
                open_until=_when(float(ou)) if ou and current == "open" else None,
                cooldown_s=float(cd) if cd else None,
            )
        )
    return views


@router.post("/routing/reload", response_model=ReloadRequested)
async def reload(request: Request, admin: Admin) -> ReloadRequested:
    """Ask every gateway replica to reload ``routing.yaml`` now. Each reports the result
    under ``GET /routing`` (``replicas[].last_reload``) within a moment."""
    notified = int(await state(request).redis.publish(CONFIG_CHANNEL, "reload"))
    await audit(request, admin.username, "config.reload", replicas=notified)
    return ReloadRequested(replicas_notified=notified)


@router.post("/cache/purge", response_model=CachePurged)
async def purge_cache(body: CachePurge, request: Request, admin: Admin) -> CachePurged:
    """Delete cached answers: one team's (team-scoped entries) or every entry."""
    admin_state = state(request)
    scope = f"t:{body.team_id}" if body.team_id is not None else None
    exact = semantic = 0
    if body.tier in ("exact", "all"):
        pattern = f"{CACHE_PREFIX}{scope}:*" if scope else f"{CACHE_PREFIX}*"
        batch: list[Any] = []
        async for key in admin_state.redis.scan_iter(match=pattern, count=_SCAN_BATCH):
            batch.append(key)
            if len(batch) >= _SCAN_BATCH:
                exact += int(await admin_state.redis.unlink(*batch))
                batch.clear()
        if batch:
            exact += int(await admin_state.redis.unlink(*batch))
    if body.tier in ("semantic", "all"):
        if scope is None:
            result = await admin_state.pool.execute("DELETE FROM semantic_cache")
        else:
            result = await admin_state.pool.execute(
                "DELETE FROM semantic_cache WHERE scope = $1", scope
            )
        semantic = int(result.split()[-1])
    await audit(
        request,
        admin.username,
        "cache.purge",
        scope or "all",
        tier=body.tier,
        exact=exact,
        semantic=semantic,
    )
    return CachePurged(exact_entries=exact, semantic_entries=semantic)


@router.get("/audit", response_model=list[AuditEntry])
async def audit_log(
    request: Request,
    _: Admin,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before_id: int | None = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
) -> list[AuditEntry]:
    rows = await state(request).pool.fetch(
        """
        SELECT * FROM audit_log
        WHERE ($1::bigint IS NULL OR id < $1) AND ($2::text IS NULL OR action = $2)
        ORDER BY id DESC LIMIT $3
        """,
        before_id,
        action,
        limit,
    )
    return [
        AuditEntry(
            id=r["id"],
            at=r["at"],
            actor=r["actor"],
            action=r["action"],
            target=r["target"],
            details=orjson.loads(r["details"]) if isinstance(r["details"], str) else r["details"],
            ip=r["ip"],
        )
        for r in rows
    ]


@router.get("/ui-config", response_model=UiConfig)
async def ui_config(request: Request, _: Admin) -> UiConfig:
    grafana = state(request).settings.grafana_url
    return UiConfig(grafana_url=str(grafana).rstrip("/") if grafana else None)
