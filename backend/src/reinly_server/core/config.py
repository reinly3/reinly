"""Environment-based configuration and secrets loading (task 3.1.8).

All settings come from environment variables with the ``REINLY_`` prefix (see
``.env.example``). Secrets can also be supplied as files, one file per setting, in the
directory named by ``REINLY_SECRETS_DIR`` (e.g. Docker/Kubernetes secrets mounted at
``/run/secrets``): a file called ``secret_key`` sets ``REINLY_SECRET_KEY``.

Outside ``local`` and ``test`` the application refuses to start with the placeholder
values from ``.env.example`` (fail fast instead of running with known secrets).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from reinly_server.core.tls import ClientAuth, tls_setting_problems, transport_problems

Environment = Literal["local", "test", "dev", "staging", "production"]
LogLevel = Literal["debug", "info", "warning", "error", "critical"]

# Placeholder values from .env.example. They are not secrets; they mark "not configured".
PLACEHOLDER_MARKERS = ("change-me", "local-only")
DEFAULT_DATABASE_URL = "postgresql+asyncpg://reinly:reinly-local-only@localhost:5432/reinly"
DEFAULT_SECRET_KEY = "change-me-local-only"  # noqa: S105 - documented placeholder, rejected outside local/test
MIN_SECRET_KEY_LENGTH = 32


class Settings(BaseSettings):
    """Typed application settings."""

    model_config = SettingsConfigDict(
        env_prefix="REINLY_",
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    env: Environment = "local"
    log_level: LogLevel = "info"
    service_name: str = "reinly-api"
    http_host: str = "127.0.0.1"
    http_port: int = Field(default=8000, ge=1, le=65535)

    # TLS (task 18.6, core/tls.py). Serve HTTPS directly, optionally requiring client
    # certificates from a private CA (mutual TLS), or state that a proxy terminates TLS.
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    tls_client_ca_file: str | None = None
    tls_client_auth: ClientAuth = "off"
    tls_terminated_by_proxy: bool = False
    # Outside local/test the database, Redis and gateway links must use TLS unless the
    # operator says the internal network is private ("not_required").
    internal_tls: Literal["required", "not_required"] = "required"

    database_url: SecretStr = SecretStr(DEFAULT_DATABASE_URL)
    db_pool_size: int = Field(default=10, ge=1, le=200)
    db_statement_timeout_ms: int = Field(default=2000, ge=100, le=60_000)

    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")
    redis_timeout_ms: int = Field(default=200, ge=10, le=10_000)

    secret_key: SecretStr = SecretStr(DEFAULT_SECRET_KEY)

    readiness_timeout_s: float = Field(default=1.0, gt=0, le=10)

    # Authentication (Phase 4). Token signing keys and the API key pepper are derived from
    # secret_key (core.security): rotating secret_key invalidates every token and API key.
    agent_token_ttl_s: int = Field(default=900, ge=60, le=900)  # US-AUTH-02 AC3: <= 15 min
    admin_access_token_ttl_s: int = Field(default=900, ge=60, le=3600)
    admin_refresh_token_ttl_s: int = Field(default=7 * 24 * 3600, ge=3600, le=30 * 24 * 3600)
    login_max_failures: int = Field(default=5, ge=1, le=100)  # then the account is locked
    login_lockout_s: int = Field(default=900, ge=60, le=24 * 3600)
    login_attempts_per_minute: int = Field(default=10, ge=1, le=1000)  # per client IP
    # Actions and audit log (Phase 5)
    evaluation_timeout_ms: int = Field(default=2000, ge=50, le=30_000)  # then fail closed
    audit_sealer_enabled: bool = True
    audit_seal_interval_ms: int = Field(default=500, ge=50, le=60_000)
    audit_seal_batch: int = Field(default=1000, ge=1, le=100_000)
    audit_checkpoint_interval_s: int = Field(default=3600, ge=1, le=7 * 24 * 3600)
    audit_retention_days: int = Field(default=365, ge=30, le=3650)  # NFR-20, OQ-19
    audit_partitions_ahead: int = Field(default=3, ge=1, le=24)  # monthly partitions
    # Privacy (18.7, docs/operations/privacy.md): finished actions keep their parameters,
    # context and execution result this long, then only the hash, type, resource, decision
    # and audit trail remain. None keeps them forever. Old login sessions (IP, user agent)
    # are deleted after session_retention_days.
    action_data_retention_days: int | None = Field(default=90, ge=1, le=3650)
    session_retention_days: int = Field(default=30, ge=1, le=3650)
    privacy_purge_interval_ms: int = Field(default=3_600_000, ge=1000)
    privacy_purge_batch: int = Field(default=500, ge=1, le=10_000)
    outbox_relay_enabled: bool = True
    outbox_relay_interval_ms: int = Field(default=200, ge=20, le=60_000)
    # Approvals (Phase 9)
    approval_sweeper_enabled: bool = True
    approval_sweep_interval_ms: int = Field(default=5000, ge=100, le=600_000)
    approval_webhook_url: str | None = None  # MVP notification channel (US-APR-06)
    approval_webhook_secret: SecretStr | None = None  # HMAC key for X-Reinly-Signature
    approval_notify_interval_ms: int = Field(default=2000, ge=100, le=600_000)
    budget_check_interval_ms: int = Field(default=60_000, ge=1000, le=3_600_000)  # 15.7
    alert_check_interval_ms: int = Field(default=60_000, ge=1000, le=3_600_000)  # 16.5
    analytics_refresh_interval_ms: int = Field(default=300_000, ge=10_000, le=86_400_000)  # 16.10
    weekly_report_check_interval_ms: int = Field(default=3_600_000, ge=60_000, le=86_400_000)
    dashboard_url: str | None = None  # for links in notifications
    # SSO for the dashboard (17.11, docs/architecture/13-sso-oidc.md). Off unless an issuer is set.
    oidc_issuer: str | None = None  # exact issuer; discovery at <issuer>/.well-known/...
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_redirect_uri: str | None = None  # this API's /v1/admin/auth/oidc/callback, as registered
    oidc_scopes: str = "openid email profile"
    oidc_label: str = "Single sign-on"
    oidc_allowed_email_domains: list[str] = Field(default_factory=list)  # empty: any domain
    oidc_group_claim: str | None = None  # e.g. "groups"
    oidc_group_role_map: dict[str, str] = Field(default_factory=dict)  # group -> role
    oidc_jit_tenant_id: str | None = None  # set to create unknown users (role auditor)
    oidc_require_sso: bool = False  # password login only for break-glass e-mails
    oidc_break_glass_emails: list[str] = Field(default_factory=list)
    # Slack approvals (17.9). One workspace, one tenant, one channel per deployment.
    slack_bot_token: SecretStr | None = None
    slack_signing_secret: SecretStr | None = None
    slack_channel: str | None = None  # channel ID, e.g. C0123456789
    slack_tenant_id: str | None = None
    slack_notify_interval_ms: int = Field(default=3000, ge=500, le=600_000)
    slack_api_url: str = "https://slack.com/api"
    # SIEM export of the audit log (17.10)
    siem_http_url: str | None = None  # JSON batches, POST, signed like the webhooks
    siem_http_secret: SecretStr | None = None
    siem_http_authorization: SecretStr | None = None  # e.g. "Splunk <HEC token>"
    siem_syslog_address: str | None = None  # host:port
    siem_syslog_protocol: Literal["udp", "tcp", "tls"] = "tcp"
    siem_export_interval_ms: int = Field(default=5000, ge=500, le=600_000)
    siem_batch_size: int = Field(default=500, ge=1, le=5000)
    # Execution gateway (Phase 10): internal URL; unset = nothing executes in gateway mode
    gateway_url: str | None = None
    gateway_timeout_s: float = Field(default=30, gt=0, le=600)
    gateway_ca_file: str | None = None  # private CA that signed the gateway's certificate
    gateway_client_cert_file: str | None = None  # the API's certificate for gateway mTLS
    gateway_client_key_file: str | None = None
    # Agent control stream (Phase 11, SSE)
    control_stream_block_ms: int = Field(default=15_000, ge=100, le=60_000)
    control_stream_max_s: int = Field(default=900, ge=1, le=3600)

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: SecretStr | None = None

    # Rate limiting (3.2.10). Fixed one-minute windows per client, stored in Redis.
    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = Field(default=600, ge=1, le=1_000_000)
    # What to do if Redis can't be reached: "deny" (fail closed, the only choice outside
    # local/test) or "allow" (convenience for local development without Redis).
    rate_limit_on_redis_error: Literal["deny", "allow"] = "deny"
    # Quotas on proposals (18.14, actions/quotas.py), on top of the per-client limit: per
    # agent and per tenant per minute, and a cap on one agent's actions waiting for a human
    # (approval flooding, threat T-09). 0 turns a quota off.
    agent_actions_per_minute: int = Field(default=600, ge=0, le=1_000_000)
    tenant_actions_per_minute: int = Field(default=6000, ge=0, le=10_000_000)
    agent_max_pending_approvals: int = Field(default=50, ge=0, le=100_000)

    # Observability (3.2.5)
    metrics_enabled: bool = True
    metrics_token: SecretStr | None = (
        None  # if set, /metrics requires "Authorization: Bearer <token>"
    )
    otel_exporter_otlp_endpoint: str | None = (
        None  # e.g. http://otel-collector:4318; unset = tracing off
    )
    otel_sample_ratio: float = Field(default=1.0, ge=0, le=1)

    @field_validator("database_url", mode="before")
    @classmethod
    def _use_async_driver(cls, value: object) -> object:
        """Accept plain ``postgresql://`` URLs (as in .env.example) and use asyncpg."""
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            for prefix in ("postgresql://", "postgres://"):
                if raw.startswith(prefix):
                    return "postgresql+asyncpg://" + raw[len(prefix) :]
        return value

    @model_validator(mode="after")
    def _integrations_complete(self) -> Settings:
        """Half-configured integrations are refused in every environment (fail closed)."""
        problems = []
        if self.oidc_issuer and not (
            self.oidc_client_id and self.oidc_client_secret and self.oidc_redirect_uri
        ):
            problems.append("SSO needs REINLY_OIDC_CLIENT_ID, _CLIENT_SECRET and _REDIRECT_URI")
        roles = {"superadmin", "approver", "auditor"}
        if any(role not in roles for role in self.oidc_group_role_map.values()):
            problems.append(
                "REINLY_OIDC_GROUP_ROLE_MAP roles must be superadmin, approver or auditor"
            )
        if self.oidc_group_role_map and not self.oidc_group_claim:
            problems.append("REINLY_OIDC_GROUP_ROLE_MAP needs REINLY_OIDC_GROUP_CLAIM")
        if self.oidc_require_sso and not self.oidc_issuer:
            problems.append("REINLY_OIDC_REQUIRE_SSO needs SSO to be configured")
        slack = (
            self.slack_bot_token,
            self.slack_signing_secret,
            self.slack_channel,
            self.slack_tenant_id,
        )
        if any(v is not None for v in slack) and not all(v is not None for v in slack):
            problems.append(
                "Slack needs REINLY_SLACK_BOT_TOKEN, _SIGNING_SECRET, _CHANNEL and _TENANT_ID"
            )
        if self.siem_http_url and self.siem_http_secret is None:
            problems.append("REINLY_SIEM_HTTP_SECRET is required with REINLY_SIEM_HTTP_URL")
        problems += tls_setting_problems(
            "REINLY_", self.tls_cert_file, self.tls_key_file, self.tls_client_ca_file,
            self.tls_client_auth,
        )  # fmt: skip
        if bool(self.gateway_client_cert_file) != bool(self.gateway_client_key_file):
            problems.append(
                "REINLY_GATEWAY_CLIENT_CERT_FILE and REINLY_GATEWAY_CLIENT_KEY_FILE go together"
            )
        if problems:
            raise ValueError("incomplete integration settings: " + "; ".join(problems))
        return self

    @model_validator(mode="after")
    def _reject_placeholders_outside_local(self) -> Settings:
        if self.env in ("local", "test"):
            return self
        problems = []
        key = self.secret_key.get_secret_value()
        if any(m in key for m in PLACEHOLDER_MARKERS) or len(key) < MIN_SECRET_KEY_LENGTH:
            problems.append(
                "REINLY_SECRET_KEY must be a random value of at least "
                f"{MIN_SECRET_KEY_LENGTH} characters"
            )
        if any(m in self.database_url.get_secret_value() for m in PLACEHOLDER_MARKERS):
            problems.append("REINLY_DATABASE_URL still uses the local placeholder credentials")
        bootstrap = self.bootstrap_admin_password
        if bootstrap is not None and any(
            m in bootstrap.get_secret_value() for m in PLACEHOLDER_MARKERS
        ):
            problems.append(
                "REINLY_BOOTSTRAP_ADMIN_PASSWORD uses the local placeholder; unset it to get a "
                "random password"
            )
        webhook = self.approval_webhook_url
        if webhook is not None and not webhook.startswith("https://"):
            problems.append("REINLY_APPROVAL_WEBHOOK_URL must use https outside local/test")
        if webhook is not None and self.approval_webhook_secret is None:
            problems.append("REINLY_APPROVAL_WEBHOOK_SECRET is required with a webhook URL")
        if self.oidc_issuer is not None:
            if not self.oidc_issuer.startswith("https://"):
                problems.append("REINLY_OIDC_ISSUER must use https outside local/test")
            if not (self.oidc_redirect_uri or "").startswith("https://"):
                problems.append("REINLY_OIDC_REDIRECT_URI must be an https URL")
        if self.siem_http_url is not None and not self.siem_http_url.startswith("https://"):
            problems.append("REINLY_SIEM_HTTP_URL must use https outside local/test")
        if self.siem_syslog_address is not None and self.siem_syslog_protocol != "tls":
            problems.append("REINLY_SIEM_SYSLOG_PROTOCOL must be 'tls' outside local/test")
        if self.rate_limit_on_redis_error != "deny":
            problems.append("REINLY_RATE_LIMIT_ON_REDIS_ERROR must be 'deny' outside local/test")
        problems += transport_problems(
            "REINLY_",
            serves_tls=bool(self.tls_cert_file),
            terminated_by_proxy=self.tls_terminated_by_proxy,
            internal_tls=self.internal_tls,
            database_url=self.database_url.get_secret_value(),
            redis_url=self.redis_url.get_secret_value(),
            internal_urls={"GATEWAY_URL": self.gateway_url},
        )
        if problems:
            raise ValueError(f"unsafe configuration for env={self.env!r}: " + "; ".join(problems))
        return self

    @property
    def is_local(self) -> bool:
        return self.env in ("local", "test")


def _read_secret_files(directory: Path) -> dict[str, str]:
    """Settings supplied as files: ``<dir>/<field name>`` (e.g. /run/secrets/secret_key)."""
    values: dict[str, str] = {}
    for name in Settings.model_fields:
        path = directory / name
        if path.is_file():
            values[name] = path.read_text(encoding="utf-8").strip()
    return values


def load_settings(**overrides: Any) -> Settings:
    """Build settings: secret files < environment variables < explicit overrides.

    Environment variables win over secret files so that a deployment can still override
    one value without rewriting mounted secrets.
    """
    values: dict[str, Any] = {}
    secrets_dir = os.environ.get("REINLY_SECRETS_DIR")
    if secrets_dir and Path(secrets_dir).is_dir():
        env_set = {name for name in Settings.model_fields if f"REINLY_{name.upper()}" in os.environ}
        values.update(
            {k: v for k, v in _read_secret_files(Path(secrets_dir)).items() if k not in env_set}
        )
    values.update(overrides)
    return Settings(**values)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings (cached). Tests should use ``load_settings`` instead."""
    return load_settings()
