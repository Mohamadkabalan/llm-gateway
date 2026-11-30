"""``/admin/api/prompts``: the prompt registry (PLAN.md §12, §13).

Versions are immutable and append-only. Labels are movable pointers: "roll forward"
moves a label to a newer version, "roll back" moves it to an older one, and requests that
pin a version are never affected. Gateways see a label move within 5 seconds, their
label cache TTL. Every save and every label move is in the audit log.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

import orjson
from fastapi import APIRouter, Depends, Request, status

from switchboard.admin.context import AdminError, audit, current_admin, state
from switchboard.admin.schemas import (
    CreatedPromptVersion,
    LabelMove,
    LabelMoved,
    NewPromptVersion,
    Ok,
    PromptDetail,
    PromptLabel,
    PromptMessage,
    PromptSummary,
    PromptVersionUsage,
    PromptVersionView,
)
from switchboard.admin.security import Session
from switchboard.prompts.manage import (
    PromptError,
    check_label,
    check_name,
    create_version,
    delete_label,
    set_label,
)

router = APIRouter(prefix="/admin/api/prompts", tags=["prompts"])
Admin = Annotated[Session, Depends(current_admin)]


def _error(exc: PromptError) -> AdminError:
    code = "not_found" if exc.status == 404 else "invalid_prompt"
    return AdminError(exc.status, str(exc), code)


def _messages(raw: Any) -> list[PromptMessage]:
    data = orjson.loads(raw) if isinstance(raw, str | bytes) else raw
    return [PromptMessage(role=m["role"], content=m["content"]) for m in data]


@router.get("", response_model=list[PromptSummary])
async def list_prompts(request: Request, _: Admin) -> list[PromptSummary]:
    rows = await state(request).pool.fetch(
        """
        SELECT p.name, p.description,
               max(v.version) AS latest, max(v.created_at) AS updated_at,
               coalesce((SELECT jsonb_object_agg(l.label, l.version) FROM prompt_labels l
                         WHERE l.prompt_id = p.id), '{}'::jsonb) AS labels
        FROM prompts p JOIN prompt_versions v ON v.prompt_id = p.id
        GROUP BY p.id ORDER BY p.name
        """
    )
    return [
        PromptSummary(
            name=r["name"],
            description=r["description"],
            latest_version=r["latest"],
            labels=orjson.loads(r["labels"]) if isinstance(r["labels"], str) else r["labels"],
            updated_at=r["updated_at"],
        )
        for r in rows
    ]


@router.get("/{name}", response_model=PromptDetail)
async def get_prompt(name: str, request: Request, _: Admin) -> PromptDetail:
    pool = state(request).pool
    prompt = await pool.fetchrow("SELECT * FROM prompts WHERE name = $1", name)
    if prompt is None:
        raise AdminError(404, f"No prompt named '{name}'.", "not_found")
    versions = await pool.fetch(
        "SELECT * FROM prompt_versions WHERE prompt_id = $1 ORDER BY version DESC", prompt["id"]
    )
    labels = await pool.fetch(
        "SELECT * FROM prompt_labels WHERE prompt_id = $1 ORDER BY label", prompt["id"]
    )
    usage = await pool.fetch(
        """
        SELECT prompt_version AS version, count(*) AS requests,
               coalesce(sum(cost_usd), 0) AS spent,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
               avg((http_status >= 500)::int) AS errors
        FROM usage_events
        WHERE prompt_name = $1 AND created_at >= $2
        GROUP BY prompt_version ORDER BY prompt_version DESC
        """,
        name,
        datetime.now(UTC) - timedelta(days=30),
    )
    return PromptDetail(
        name=prompt["name"],
        description=prompt["description"],
        created_by=prompt["created_by"],
        created_at=prompt["created_at"],
        labels=[
            PromptLabel(
                label=r["label"],
                version=r["version"],
                updated_by=r["updated_by"],
                updated_at=r["updated_at"],
            )
            for r in labels
        ],
        versions=[
            PromptVersionView(
                version=r["version"],
                messages=_messages(r["template"]),
                variables=list(r["variables"]),
                note=r["note"],
                created_by=r["created_by"],
                created_at=r["created_at"],
            )
            for r in versions
        ],
        usage=[
            PromptVersionUsage(
                version=r["version"],
                requests=r["requests"],
                spent_usd=Decimal(r["spent"]),
                latency_p50_ms=r["p50"],
                error_rate=float(r["errors"] or 0),
            )
            for r in usage
        ],
    )


@router.post(
    "/{name}/versions", response_model=CreatedPromptVersion, status_code=status.HTTP_201_CREATED
)
async def add_version(
    name: str, body: NewPromptVersion, request: Request, admin: Admin
) -> CreatedPromptVersion:
    """Save a new version; the prompt is created with its first version."""
    try:
        version = await create_version(
            state(request).pool,
            check_name(name),
            [m.model_dump() for m in body.messages],
            actor=admin.username,
            variables=body.variables,
            note=body.note,
            description=body.description,
        )
    except PromptError as exc:
        raise _error(exc) from None
    await audit(request, admin.username, "prompt.version", f"{name}@{version}", note=body.note)
    return CreatedPromptVersion(name=name, version=version)


@router.put("/{name}/labels/{label}", response_model=LabelMoved)
async def move_label(
    name: str, label: str, body: LabelMove, request: Request, admin: Admin
) -> LabelMoved:
    try:
        previous = await set_label(
            state(request).pool, name, check_label(label), body.version, actor=admin.username
        )
    except PromptError as exc:
        raise _error(exc) from None
    await audit(
        request,
        admin.username,
        "prompt.label",
        f"{name}:{label}",
        version=body.version,
        previous=previous,
    )
    return LabelMoved(label=label, version=body.version, previous=previous)


@router.delete("/{name}/labels/{label}", response_model=Ok)
async def remove_label(name: str, label: str, request: Request, admin: Admin) -> Ok:
    try:
        removed = await delete_label(state(request).pool, name, label)
    except PromptError as exc:
        raise _error(exc) from None
    await audit(request, admin.username, "prompt.unlabel", f"{name}:{label}", version=removed)
    return Ok()
