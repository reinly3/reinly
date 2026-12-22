"""SDK configuration (12.1.2, 12.1.10).

Fail closed is the only production behaviour: if Reinly can't be reached, the governed
call is not made and :class:`~reinly.errors.GovernanceUnavailable` is raised. There is no
fail-open switch (04-failure-modes.md §2). ``on_unavailable="raise_only_in_dev"`` exists for
local development only (``REINLY_ENV=local``): it still never runs the call, but skips the
retries and the circuit breaker so a missing local server fails at once with a hint.
"""

from __future__ import annotations

import os
import ssl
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
    # TLS (task 18.6): a private CA to trust, and a client certificate for servers that
    # require mutual TLS. Paths to PEM files; leave unset to use the system trust store.
    ca_file: str | None = None
    client_cert_file: str | None = None
    client_key_file: str | None = field(default=None, repr=False)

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
        if bool(self.client_cert_file) != bool(self.client_key_file):
            raise ConfigurationError("client_cert_file and client_key_file go together")
        for name in ("ca_file", "client_cert_file", "client_key_file"):
            path = getattr(self, name)
            if path and not os.path.isfile(path):
                raise ConfigurationError(f"{name} not found: {path}")

    @property
    def is_dev(self) -> bool:
        return self.environment in ("local", "test")

    @property
    def dev_fast_fail(self) -> bool:
        return self.on_unavailable == "raise_only_in_dev"

    def ssl_context(self) -> ssl.SSLContext | None:
        """The TLS context for these settings; None means the system defaults."""
        if not (self.ca_file or self.client_cert_file):
            return None
        context = ssl.create_default_context(cafile=self.ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.client_cert_file and self.client_key_file:
            context.load_cert_chain(self.client_cert_file, self.client_key_file)
        return context

    def with_options(self, **changes: Any) -> ReinlyConfig:
        return replace(self, **changes)

    @classmethod
    def from_env(cls, **overrides: Any) -> ReinlyConfig:
        """Read ``REINLY_BASE_URL``, ``REINLY_API_KEY``, ``REINLY_ENV``, ``REINLY_ENFORCEMENT``.

        TLS files come from ``REINLY_CA_FILE``, ``REINLY_CLIENT_CERT_FILE`` and
        ``REINLY_CLIENT_KEY_FILE``.
        """
        values: dict[str, Any] = {
            "base_url": os.environ.get("REINLY_BASE_URL", ""),
            "api_key": os.environ.get("REINLY_API_KEY", ""),
            "environment": os.environ.get("REINLY_ENV", "production"),
        }
        for name in ("ca_file", "client_cert_file", "client_key_file"):
            if os.environ.get(f"REINLY_{name.upper()}"):
                values[name] = os.environ[f"REINLY_{name.upper()}"]
        if os.environ.get("REINLY_ENFORCEMENT"):
            values["enforcement"] = os.environ["REINLY_ENFORCEMENT"]
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)
