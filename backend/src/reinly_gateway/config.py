"""Gateway settings (``REINLY_GATEWAY_`` environment variables).

Registries of what the gateway may touch are deployment configuration, not data an agent
or the control plane can change: file roots, sandbox profiles and git working copies.
Credentials are in the vault (``gateway.credentials``), encrypted under ``kek``.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from reinly_server.core.tls import ClientAuth, tls_setting_problems, transport_problems

Environment = Literal["local", "test", "dev", "staging", "production"]


class SandboxProfile(BaseModel):
    """How terminal commands run (10.2.3, 10.2.4, 10.2.9)."""

    runner: Literal["docker", "local"] = "docker"
    workdir: str  # host directory mounted (or used) as the working directory
    image: str = "reinly/sandbox:latest"
    network: bool = False  # docker runner: no network unless explicitly enabled
    read_only_workdir: bool = False
    allow_shell: bool = False  # shell strings need explicit opt-in
    allowed_commands: list[str] | None = None  # None = any program not denied
    denied_commands: list[str] = Field(default_factory=list)
    cpu_seconds: int = Field(default=60, ge=1, le=3600)
    memory_mb: int = Field(default=512, ge=16, le=65536)
    max_processes: int = Field(default=64, ge=1, le=4096)
    max_output_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    max_timeout_s: int = Field(default=300, ge=1, le=3600)


class RepoConfig(BaseModel):
    path: str  # working copy on the gateway host
    protected_branches: list[str] = Field(default_factory=lambda: ["main", "master", "release/*"])
    allow_force_push_protected: bool = False
    author_name: str = "Reinly Gateway"
    author_email: str = "gateway@reinly.invalid"


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="REINLY_GATEWAY_", env_file=None, extra="ignore", case_sensitive=False
    )

    env: Environment = "local"
    http_host: str = "127.0.0.1"
    http_port: int = Field(default=8100, ge=1, le=65535)
    # TLS (task 18.6): as the API's REINLY_TLS_* settings. With client_auth "required",
    # only callers holding a certificate from tls_client_ca_file (the API) can connect.
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    tls_client_ca_file: str | None = None
    tls_client_auth: ClientAuth = "off"
    tls_terminated_by_proxy: bool = False
    internal_tls: Literal["required", "not_required"] = "required"
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://reinly:reinly-local-only@localhost:5432/reinly"
    )
    redis_url: SecretStr | None = None  # fast path for single-use tokens (DB is the authority)
    jwks: str | None = None  # control plane public keys (JSON); or fetched from jwks_url
    jwks_url: str | None = None
    kek: SecretStr | None = None  # base64 of 32 random bytes; required to use credentials
    kek_id: str = "kek-1"
    file_roots: dict[str, str] = Field(default_factory=dict)  # name -> host directory
    system_file_roots: list[str] = Field(default_factory=list)  # roots mounted at "/"
    sandboxes: dict[str, SandboxProfile] = Field(default_factory=dict)
    repos: dict[str, RepoConfig] = Field(default_factory=dict)
    http_allowed_hosts: list[str] = Field(default_factory=list)  # besides registered targets
    allow_private_hosts: bool = False  # local testing only
    max_execution_s: int = Field(default=300, ge=1, le=3600)
    max_http_response_bytes: int = Field(default=5_242_880, ge=1024, le=104_857_600)

    @field_validator("database_url", mode="before")
    @classmethod
    def _async_driver(cls, value: object) -> object:
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            for prefix in ("postgresql://", "postgres://"):
                if raw.startswith(prefix):
                    return "postgresql+asyncpg://" + raw[len(prefix) :]
        return value

    @model_validator(mode="after")
    def _tls_complete(self) -> GatewaySettings:
        problems = tls_setting_problems(
            "REINLY_GATEWAY_", self.tls_cert_file, self.tls_key_file, self.tls_client_ca_file,
            self.tls_client_auth,
        )  # fmt: skip
        if problems:
            raise ValueError("incomplete gateway TLS settings: " + "; ".join(problems))
        return self

    @model_validator(mode="after")
    def _safe_outside_local(self) -> GatewaySettings:
        if self.env in ("local", "test"):
            return self
        problems = transport_problems(
            "REINLY_GATEWAY_",
            serves_tls=bool(self.tls_cert_file),
            terminated_by_proxy=self.tls_terminated_by_proxy,
            internal_tls=self.internal_tls,
            database_url=self.database_url.get_secret_value(),
            redis_url=self.redis_url.get_secret_value() if self.redis_url else None,
            internal_urls={"JWKS_URL": self.jwks_url},
            internal_only=True,  # only the API reaches the gateway
        )
        if self.allow_private_hosts:
            problems.append("REINLY_GATEWAY_ALLOW_PRIVATE_HOSTS is for local testing only")
        for name, profile in self.sandboxes.items():
            if profile.runner == "local":
                problems.append(f"sandbox {name!r}: the local runner is not a sandbox")
        if "local-only" in self.database_url.get_secret_value():
            problems.append("REINLY_GATEWAY_DATABASE_URL uses the local placeholder")
        if problems:
            raise ValueError("unsafe gateway configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_gateway_settings() -> GatewaySettings:
    return GatewaySettings()
