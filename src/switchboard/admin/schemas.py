"""Request and response bodies of the admin API.

They are the contract with the admin UI: its TypeScript types are generated from the
OpenAPI schema these produce (``web/admin``, ``make admin-types``). Money is a decimal
string on the wire, so no float ever touches a budget.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
Usd = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Tag = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,64}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- auth --------------------------------------------------------------------------------


class LoginRequest(Model):
    username: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class Me(Model):
    username: str
    session_expires_in: int = Field(description="Seconds until the session's hard limit.")


class Ok(Model):
    ok: bool = True


class ErrorDetail(Model):
    message: str
    code: str


class ErrorBody(Model):
    error: ErrorDetail


# --- teams and keys ----------------------------------------------------------------------


class Limits(Model):
    """A team's or key's limits. Absent or null means "no limit"."""

    monthly_budget_usd: Usd | None = None
    soft_budget_usd: Usd | None = None
    rpm_limit: Annotated[int, Field(gt=0)] | None = None
    tpm_limit: Annotated[int, Field(gt=0)] | None = None
    allowed_models: list[Annotated[str, StringConstraints(min_length=1, max_length=256)]] | None = (
        None
    )


class LimitsPatch(Limits):
    """Only the fields present change; ``null`` removes a limit."""


class Team(Limits):
    id: UUID
    name: str
    created_at: datetime
    keys: int = Field(description="Active keys.")
    spent_usd: Decimal = Field(description="Spend this calendar month (UTC), from the ledger.")
    utilization: float | None = Field(description="spent / monthly budget, if there is one.")


class TeamCreate(Limits):
    name: Name


class Key(Limits):
    id: UUID
    team_id: UUID
    team: str
    name: str
    prefix: str
    status: Literal["active", "revoked"]
    tags: list[str]
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    last_used_at: datetime | None
    spent_usd: Decimal = Field(description="Spend this calendar month (UTC).")


class KeyCreate(Limits):
    team_id: UUID
    name: Name
    tags: list[Tag] = Field(default_factory=list, max_length=32)
    expires_in_days: Annotated[int, Field(ge=1, le=3650)] | None = None


class KeyPatch(LimitsPatch):
    tags: list[Tag] | None = Field(default=None, max_length=32)


class CreatedKey(Model):
    key: Key
    secret: str = Field(description="The API key. Shown this once; only its hash is stored.")


# --- usage -------------------------------------------------------------------------------


class Overview(Model):
    month_start: date
    spent_usd: Decimal
    saved_usd: Decimal
    requests: int
    error_rate: float = Field(description="Share of requests that ended in a 5xx.")
    cache_hit_rate: float | None = Field(description="Hits over requests on cached routes.")
    teams: list[TeamSpend]


class TeamSpend(Model):
    team_id: UUID
    team: str
    spent_usd: Decimal
    requests: int
    monthly_budget_usd: Decimal | None


class DailySpend(Model):
    day: date
    group: str
    spent_usd: Decimal
    requests: int


class Latency(Model):
    model: str
    requests: int
    p50_ms: float | None
    p95_ms: float | None
    ttft_p50_ms: float | None
    ttft_p95_ms: float | None


class UsageRow(Model):
    id: UUID
    created_at: datetime
    request_id: str
    trace_id: str | None
    team: str
    key: str
    requested_model: str
    model: str | None
    status: str
    http_status: int
    cache_status: str
    fallback_used: bool
    stream: bool
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal
    saved_usd: Decimal
    latency_ms: int
    ttft_ms: int | None


class UsagePage(Model):
    rows: list[UsageRow]
    next_before: datetime | None = Field(description="Pass as `before` for the next page.")


# --- routing and operations --------------------------------------------------------------


class AliasView(Model):
    name: str
    description: str | None
    targets: list[str]
    weights: list[int]
    fallbacks: list[str]
    sticky: str
    hedge_after_s: float | None
    cache: str | None = Field(description="e.g. 'exact 1h, semantic 0.95' or null.")


class RuleView(Model):
    name: str
    when: dict[str, object]
    use: dict[str, object]


class ReloadView(Model):
    trigger: str
    result: str
    at: datetime
    problems: list[str]


class ReplicaView(Model):
    replica: str
    version: str
    pricing_version: str | None
    providers: list[str]
    disabled_providers: list[str]
    started_at: datetime
    reported_at: datetime
    last_reload: ReloadView | None


class RoutingView(Model):
    source: str
    version: str | None = Field(description="Hash of the file on disk, if it is valid.")
    yaml: str
    problems: list[str] = Field(description="Validation problems of the file on disk.")
    aliases: list[AliasView]
    rules: list[RuleView]
    models: list[str]
    replicas: list[ReplicaView]


class BreakerView(Model):
    model: str
    state: Literal["closed", "half_open", "open"]
    open_until: datetime | None
    cooldown_s: float | None


class ReloadRequested(Model):
    replicas_notified: int


class CachePurge(Model):
    team_id: UUID | None = Field(
        default=None, description="Only this team's entries (team scope); omit for all."
    )
    tier: Literal["exact", "semantic", "all"] = "all"


class CachePurged(Model):
    exact_entries: int
    semantic_entries: int


class AuditEntry(Model):
    id: int
    at: datetime
    actor: str
    action: str
    target: str | None
    details: dict[str, object]
    ip: str | None


# --- prompts -------------------------------------------------------------------------------

PromptRole = Literal["system", "developer", "user", "assistant"]


class PromptMessage(Model):
    role: PromptRole
    content: Annotated[str, StringConstraints(min_length=1, max_length=200_000)]


class PromptSummary(Model):
    name: str
    description: str | None
    latest_version: int
    labels: dict[str, int] = Field(description="label → version")
    updated_at: datetime = Field(description="When the latest version was created.")


class PromptVersionView(Model):
    version: int
    messages: list[PromptMessage]
    variables: list[str]
    note: str | None
    created_by: str
    created_at: datetime


class PromptLabel(Model):
    label: str
    version: int
    updated_by: str
    updated_at: datetime


class PromptVersionUsage(Model):
    version: int
    requests: int
    spent_usd: Decimal
    latency_p50_ms: float | None
    error_rate: float


class PromptDetail(Model):
    name: str
    description: str | None
    created_by: str
    created_at: datetime
    labels: list[PromptLabel]
    versions: list[PromptVersionView] = Field(description="Newest first.")
    usage: list[PromptVersionUsage] = Field(description="Per version, last 30 days.")


class NewPromptVersion(Model):
    messages: list[PromptMessage] = Field(min_length=1, max_length=100)
    variables: (
        list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]] | None
    ) = Field(default=None, description="If given, must name exactly the placeholders used.")
    note: Annotated[str, StringConstraints(max_length=500)] | None = None
    description: Annotated[str, StringConstraints(max_length=500)] | None = None


class CreatedPromptVersion(Model):
    name: str
    version: int


class LabelMove(Model):
    version: Annotated[int, Field(ge=1)]


class LabelMoved(Model):
    label: str
    version: int
    previous: int | None


class UiConfig(Model):
    grafana_url: str | None
    tempo_datasource_uid: str = "tempo"


Overview.model_rebuild()
