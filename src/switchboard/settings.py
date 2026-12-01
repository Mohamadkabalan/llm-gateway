"""Process settings, read from environment variables prefixed with ``SWITCHBOARD_``.

Settings cover how the process runs (ports, connections, logging). What the gateway
routes lives in the routing config file (see ``switchboard.routing``).
"""

from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, HttpUrl, PostgresDsn, RedisDsn, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LogFormat(StrEnum):
    JSON = "json"
    CONSOLE = "console"


LogLevel = Literal["debug", "info", "warning", "error"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SWITCHBOARD_",
        extra="ignore",
        frozen=True,
        # An empty variable means "not set": Compose passes `${VAR:-}` as "", and an
        # optional URL such as the alert webhook must then fall back to its default.
        env_ignore_empty=True,
    )

    # Containers must listen on all interfaces; compose binds published ports to 127.0.0.1.
    host: str = "0.0.0.0"  # noqa: S104
    port: int = Field(default=8080, ge=1, le=65535)
    metrics_port: int = Field(
        default=9100, ge=0, le=65535, description="Prometheus /metrics port; 0 disables it."
    )

    routing_config: Path = Path("config/routing.yaml")
    config_watch_seconds: float = Field(
        default=1.0,
        ge=0,
        le=3600,
        description="Check the routing config file for changes this often and reload it "
        "when it changes; 0 turns the watch off (SIGHUP still reloads).",
    )

    log_level: LogLevel = "info"
    log_format: LogFormat = LogFormat.JSON

    key_pepper: SecretStr | None = Field(
        default=None,
        description="Server secret mixed into every API key hash (HMAC-SHA256). Required "
        "when a database is configured; changing it invalidates every key.",
    )
    key_cache_ttl_seconds: float = Field(
        default=30.0,
        ge=0,
        le=3600,
        description="How long a looked-up key is reused; revocations are pushed sooner.",
    )
    budget_on_redis_failure: Literal["open", "closed"] = Field(
        default="open",
        description="With Redis unavailable at admission: serve requests anyway (open) or "
        "refuse those with a budget (closed). Rate limits always fail open.",
    )
    alert_webhook_url: HttpUrl | None = Field(
        default=None, description="Soft budget alerts are POSTed here (Slack-compatible JSON)."
    )
    usage_queue_size: int = Field(default=10_000, ge=1)
    usage_batch_rows: int = Field(default=500, ge=1)
    usage_flush_seconds: float = Field(default=0.25, gt=0, le=60)
    migrations_dir: Path = Path("migrations")
    max_request_bytes: int = Field(
        default=8 * 1024 * 1024, ge=1024, description="Larger request bodies get a 413."
    )

    semantic_cache_dimensions: int = Field(
        default=1536,
        ge=1,
        le=2000,  # pgvector's HNSW index limit for the vector type
        description="Embedding size stored by the semantic cache. It is the size of the "
        "semantic_cache.embedding column, so changing it needs `switchboard "
        "semantic-cache reset`. Embedding requests ask for this many dimensions.",
    )

    otlp_endpoint: HttpUrl | None = Field(
        default=None,
        description="OTLP/HTTP base URL for traces (e.g. http://tempo:4318); unset: no tracing.",
    )
    trace_sample_ratio: float = Field(
        default=0.1,
        ge=0,
        le=1,
        description="Share of requests traced (parent-based: an incoming traceparent decides).",
    )

    # --- admin API (`switchboard serve-admin`, PLAN.md §11, §13) ---------------------
    admin_port: int = Field(default=8081, ge=1, le=65535)
    admin_origins: list[str] = Field(
        default=["http://127.0.0.1:7081", "http://localhost:7081"],
        description="Origins allowed to make admin changes (the admin UI's URL). A JSON "
        "list in the environment: '[\"https://admin.example.com\"]'.",
    )
    admin_cookie_secure: bool = Field(
        default=True,
        description="Mark the session cookie Secure. Browsers accept Secure cookies from "
        "http://localhost and http://127.0.0.1, so this stays on locally too.",
    )
    admin_session_idle_seconds: int = Field(default=1800, ge=60, le=86_400)
    admin_session_max_seconds: int = Field(default=43_200, ge=300, le=604_800)
    admin_trust_forwarded_for: bool = Field(
        default=True,
        description="Take the client address from X-Forwarded-For (set by the admin UI's "
        "proxy). Only safe because the admin API is not reachable from browsers directly.",
    )
    grafana_url: HttpUrl | None = Field(
        default=None, description="Where the admin UI links traces and dashboards."
    )

    redis_url: RedisDsn | None = None
    database_url: PostgresDsn | None = None

    shutdown_grace_seconds: float = Field(
        default=25.0,
        gt=0,
        le=600,
        description="How long in-flight requests may run after SIGTERM before being cut off.",
    )
    ready_check_timeout_seconds: float = Field(default=1.0, gt=0, le=10)
    ready_cache_seconds: float = Field(
        default=1.0, ge=0, le=60, description="Reuse dependency check results for this long."
    )

    @model_validator(mode="after")
    def _pepper_with_database(self) -> Self:
        if self.database_url is not None and self.key_pepper is None:
            raise ValueError(
                "KEY_PEPPER must be set when DATABASE_URL is: API keys are stored as "
                "HMAC hashes keyed by it (generate one with `make secrets`)"
            )
        if self.key_pepper is not None and len(self.key_pepper.get_secret_value()) < 32:
            raise ValueError("KEY_PEPPER must be at least 32 characters")
        return self
