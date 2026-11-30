"""``/admin/api/overview`` and ``/admin/api/usage/*``: reports from the usage ledger.

Everything here reads ``usage_events``. Queries are bounded by time and filtered on
the indexed columns (``team_id``/``key_id`` with ``created_at``); the request list
pages by ``created_at`` (keyset), never by offset.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from switchboard.admin.context import current_admin, state
from switchboard.admin.routes_teams import month_start
from switchboard.admin.schemas import (
    DailySpend,
    Latency,
    Overview,
    TeamSpend,
    UsagePage,
    UsageRow,
)
from switchboard.admin.security import Session

router = APIRouter(prefix="/admin/api", tags=["usage"])
Admin = Annotated[Session, Depends(current_admin)]
Days = Annotated[int, Query(ge=1, le=366)]

_HITS = "('exact_hit', 'semantic_hit')"


@router.get("/overview", response_model=Overview)
async def overview(request: Request, _: Admin) -> Overview:
    pool = state(request).pool
    start = month_start()
    totals = await pool.fetchrow(
        f"""
        SELECT count(*) AS requests,
               coalesce(sum(cost_usd), 0) AS spent, coalesce(sum(saved_usd), 0) AS saved,
               count(*) FILTER (WHERE http_status >= 500) AS errors,
               count(*) FILTER (WHERE cache_status IN {_HITS}) AS hits,
               count(*) FILTER (WHERE cache_status <> 'disabled') AS cacheable
        FROM usage_events WHERE created_at >= $1
        """,  # noqa: S608 (a constant)
        start,
    )
    assert totals is not None  # noqa: S101 (an aggregate always returns a row)
    teams = await pool.fetch(
        """
        SELECT t.id, t.name, t.monthly_budget_usd,
               coalesce(sum(u.cost_usd), 0) AS spent, count(u.id) AS requests
        FROM teams t LEFT JOIN usage_events u ON u.team_id = t.id AND u.created_at >= $1
        GROUP BY t.id ORDER BY spent DESC, t.name
        """,
        start,
    )
    requests = int(totals["requests"])
    cacheable = int(totals["cacheable"])
    return Overview(
        month_start=start.date(),
        spent_usd=Decimal(totals["spent"]),
        saved_usd=Decimal(totals["saved"]),
        requests=requests,
        error_rate=int(totals["errors"]) / requests if requests else 0.0,
        cache_hit_rate=int(totals["hits"]) / cacheable if cacheable else None,
        teams=[
            TeamSpend(
                team_id=r["id"],
                team=r["name"],
                spent_usd=Decimal(r["spent"]),
                requests=r["requests"],
                monthly_budget_usd=r["monthly_budget_usd"],
            )
            for r in teams
        ],
    )


@router.get("/usage/daily", response_model=list[DailySpend])
async def daily(
    request: Request, _: Admin, days: Days = 30, by: Literal["team", "model"] = "team"
) -> list[DailySpend]:
    group = "t.name" if by == "team" else "coalesce(u.model, u.requested_model)"
    rows = await state(request).pool.fetch(
        f"""
        SELECT (u.created_at AT TIME ZONE 'UTC')::date AS day, {group} AS grp,
               sum(u.cost_usd) AS spent, count(*) AS requests
        FROM usage_events u JOIN teams t ON t.id = u.team_id
        WHERE u.created_at >= now() - make_interval(days => $1)
        GROUP BY 1, 2 ORDER BY 1, 2
        """,  # noqa: S608 (group is one of two constants)
        days,
    )
    return [
        DailySpend(day=r["day"], group=r["grp"], spent_usd=r["spent"], requests=r["requests"])
        for r in rows
    ]


@router.get("/usage/latency", response_model=list[Latency])
async def latency(request: Request, _: Admin, days: Days = 7) -> list[Latency]:
    """Latency of successful upstream-served requests (cache hits excluded)."""
    rows = await state(request).pool.fetch(
        f"""
        SELECT model, count(*) AS requests,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) AS ttft_p50,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms) AS ttft_p95
        FROM usage_events
        WHERE created_at >= now() - make_interval(days => $1) AND status = 'ok'
          AND model IS NOT NULL AND cache_status NOT IN {_HITS}
        GROUP BY model ORDER BY requests DESC
        """,  # noqa: S608 (a constant)
        days,
    )
    return [
        Latency(
            model=r["model"],
            requests=r["requests"],
            p50_ms=r["p50"],
            p95_ms=r["p95"],
            ttft_p50_ms=r["ttft_p50"],
            ttft_p95_ms=r["ttft_p95"],
        )
        for r in rows
    ]


class RequestFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_id: UUID | None = None
    key_id: UUID | None = None
    status: Annotated[str | None, Field(max_length=32)] = None
    model: Annotated[str | None, Field(max_length=256, description="Requested or served.")] = None
    cache: Annotated[str | None, Field(max_length=32)] = None
    fallback: bool | None = None
    before: datetime | None = Field(default=None, description="The previous page's next_before.")
    limit: Annotated[int, Field(ge=1, le=200)] = 50


@router.get("/usage/requests", response_model=UsagePage)
async def requests_page(
    request: Request, _: Admin, filters: Annotated[RequestFilters, Query()]
) -> UsagePage:
    """Recent requests, newest first, filtered by any of team, key, status, model
    (requested or served), cache status and fallback."""
    f = filters
    team_id, key_id, status, model, cache = f.team_id, f.key_id, f.status, f.model, f.cache
    fallback, before, limit = f.fallback, f.before, f.limit
    where: list[str] = []
    args: list[object] = []

    def add(sql: str, value: object) -> None:
        args.append(value)
        where.append(sql.replace("?", f"${len(args)}"))

    add("u.created_at < ?", before or datetime.now(UTC))
    if team_id is not None:
        add("u.team_id = ?", team_id)
    if key_id is not None:
        add("u.key_id = ?", key_id)
    if status is not None:
        add("u.status = ?", status)
    if model is not None:
        add("(u.model = ? OR u.requested_model = ?)", model)  # both ? are one parameter
    if cache is not None:
        add("u.cache_status = ?", cache)
    if fallback is not None:
        add("u.fallback_used = ?", fallback)
    args.append(limit + 1)
    rows = await state(request).pool.fetch(
        f"""
        SELECT u.*, t.name AS team, k.name AS key_name
        FROM usage_events u
        JOIN teams t ON t.id = u.team_id
        LEFT JOIN api_keys k ON k.id = u.key_id
        WHERE {" AND ".join(where)}
        ORDER BY u.created_at DESC LIMIT ${len(args)}
        """,  # noqa: S608 (placeholders only; values are parameters)
        *args,
    )
    page = [
        UsageRow(
            id=r["id"],
            created_at=r["created_at"],
            request_id=r["request_id"],
            trace_id=r["trace_id"],
            team=r["team"],
            key=r["key_name"] or "",
            requested_model=r["requested_model"],
            model=r["model"],
            status=r["status"],
            http_status=r["http_status"],
            cache_status=r["cache_status"],
            fallback_used=r["fallback_used"],
            stream=r["stream"],
            input_tokens=r["input_tokens"],
            output_tokens=r["output_tokens"],
            cost_usd=r["cost_usd"],
            saved_usd=r["saved_usd"],
            latency_ms=r["latency_ms"],
            ttft_ms=r["ttft_ms"],
        )
        for r in rows[:limit]
    ]
    more = len(rows) > limit
    return UsagePage(rows=page, next_before=page[-1].created_at if more and page else None)
