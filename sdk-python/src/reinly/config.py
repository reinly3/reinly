"""SDK configuration (12.1.2, 12.1.10).

Fail closed is the only production behaviour: if Reinly can't be reached, the governed
call is not made and :class:`~reinly.errors.GovernanceUnavailable` is raised. There is no
fail-open switch (04-failure-modes.md §2). ``on_unavailable="raise_only_in_dev"`` exists for
local development only (``REINLY_ENV=local``): it still never runs the call, but skips the
retries and the circuit breaker so a missing local server fails at once with a hint.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import urlsplit

from reinly.errors import ConfigurationError

OnUnavailable = Literal["deny", "raise_only_in_dev"]
Enforcement = Literal["gateway", "advisory"]
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})


@dataclass(frozen=True)
class ReinlyConfig:
    base_url: str
    api_key: str = field(repr=False)
    environment: str = "production"
    enforcement: Enforcement = "gateway"
    connect_timeout: float = 5.0
    read_timeout: float = 10.0
    max_retries: int = 3
    backoff_base: float = 0.25
    backoff_max: float = 4.0
    circuit_failure_threshold: int = 5
    circuit_reset_s: float = 30.0
    on_unavailable: OnUnavailable = "deny"
    approval_timeout_s: float = 3600.0  # local cap on waiting; the server's TTL ends it first
    poll_interval_s: float = 5.0  # kill-switch polling fallback
    framework: str | None = None
    framework_version: str | None = None

    def __post_init__(self) -> None:
        if not self.base_url:
            raise ConfigurationError("base_url is required (or set REINLY_BASE_URL)")
        if not self.api_key:
            raise ConfigurationError("api_key is required (or set REINLY_API_KEY)")
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ConfigurationError("base_url must be an http(s) URL")
        if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS and not self.is_dev:
            raise ConfigurationError("base_url must use https outside local development")
        if self.on_unavailable not in ("deny", "raise_only_in_dev"):
            raise ConfigurationError(
                "on_unavailable must be 'deny' or 'raise_only_in_dev'; there is no fail-open option"
            )
        if self.on_unavailable == "raise_only_in_dev" and self.environment != "local":
            raise ConfigurationError("on_unavailable='raise_only_in_dev' needs REINLY_ENV=local")
        if self.enforcement not in ("gateway", "advisory"):
            raise ConfigurationError("enforcement must be 'gateway' or 'advisory'")
        for name in ("connect_timeout", "read_timeout", "circuit_reset_s", "poll_interval_s"):
            if getattr(self, name) <= 0:
                raise ConfigurationError(f"{name} must be positive")
        if self.max_retries < 0 or self.circuit_failure_threshold < 1:
            raise ConfigurationError("max_retries must be >= 0 and the circuit threshold >= 1")

    @property
    def is_dev(self) -> bool:
        return self.environment in ("local", "test")

    @property
    def dev_fast_fail(self) -> bool:
        return self.on_unavailable == "raise_only_in_dev"

    def with_options(self, **changes: Any) -> ReinlyConfig:
        return replace(self, **changes)

    @classmethod
    def from_env(cls, **overrides: Any) -> ReinlyConfig:
        """Read ``REINLY_BASE_URL``, ``REINLY_API_KEY``, ``REINLY_ENV``, ``REINLY_ENFORCEMENT``."""
        values: dict[str, Any] = {
            "base_url": os.environ.get("REINLY_BASE_URL", ""),
            "api_key": os.environ.get("REINLY_API_KEY", ""),
            "environment": os.environ.get("REINLY_ENV", "production"),
        }
        if os.environ.get("REINLY_ENFORCEMENT"):
            values["enforcement"] = os.environ["REINLY_ENFORCEMENT"]
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)
