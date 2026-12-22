"""Dependency container (task 3.1.5).

One :class:`Container` per application instance holds the long-lived resources
(settings, DB engine and session factory, Redis client, signing keys) and the readiness
checks.
FastAPI dependencies in :mod:`reinly_server.core.deps` read from it, so tests can build
an app with a container of fakes and no database.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from reinly_server.core.config import Settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis, create_stream_redis, ping
from reinly_server.core.security import Security

if TYPE_CHECKING:
    from reinly_server.actions.evaluation import Evaluator
    from reinly_server.audit.chain import CheckpointSigner
    from reinly_server.tokens.client import GatewayRunner
    from reinly_server.tokens.execution import ExecutionTokenSigner

logger = logging.getLogger("reinly.container")

ReadinessCheck = Callable[[], Awaitable[None]]


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None
    redis: Redis | None = None
    stream_redis: Redis | None = None  # blocking stream reads for SSE (create_stream_redis)
    readiness_checks: dict[str, ReadinessCheck] = field(default_factory=dict)
    evaluator: Evaluator | None = None  # None: the decision engine (Phase 8); tests replace it
    _security: Security | None = field(default=None, init=False, repr=False)
    _checkpoint_signer: CheckpointSigner | None = field(default=None, init=False, repr=False)
    _execution_signer: ExecutionTokenSigner | None = field(default=None, init=False, repr=False)
    gateway_client: Any = None  # httpx.AsyncClient override for tests
    metrics: Any = None  # core.metrics.Metrics of the app, set at start-up (18.18)
    _gateway_verify: Any = field(default=None, init=False, repr=False)  # ssl context or True
    integrations_http: Any = None  # httpx.AsyncClient for the IdP and Slack (tests replace it)
    _oidc: Any = field(default=None, init=False, repr=False)

    def oidc_provider(self) -> Any:
        """The configured OIDC provider (discovery and JWKS cached), or None without SSO."""
        if not self.settings.oidc_issuer:
            return None
        if self._oidc is None:
            from reinly_server.auth.oidc import OidcProvider

            self._oidc = OidcProvider(self.settings, self.integrations_http)
        return self._oidc

    @property
    def checkpoint_signer(self) -> CheckpointSigner:
        """Ed25519 key that signs audit checkpoints, derived from ``settings.secret_key``."""
        if self._checkpoint_signer is None:
            from reinly_server.audit.chain import CheckpointSigner

            self._checkpoint_signer = CheckpointSigner(self.settings.secret_key.get_secret_value())
        return self._checkpoint_signer

    @property
    def execution_signer(self) -> ExecutionTokenSigner:
        """Ed25519 key for execution tokens (ADR-0005), derived from ``settings.secret_key``."""
        if self._execution_signer is None:
            from reinly_server.tokens.execution import ExecutionTokenSigner

            secret = self.settings.secret_key.get_secret_value()
            self._execution_signer = ExecutionTokenSigner(secret)
        return self._execution_signer

    def gateway_runner(self) -> GatewayRunner | None:
        if not self.settings.gateway_url:
            return None
        from reinly_server.tokens.client import GatewayRunner

        if self._gateway_verify is None:
            from reinly_server.core.tls import client_ssl_context

            context = client_ssl_context(
                self.settings.gateway_ca_file,
                self.settings.gateway_client_cert_file,
                self.settings.gateway_client_key_file,
            )
            self._gateway_verify = context if context is not None else True
        return GatewayRunner(
            self.execution_signer, self.settings.gateway_url, self.settings.gateway_timeout_s,
            self.gateway_client, self._gateway_verify,
        )  # fmt: skip

    @property
    def security(self) -> Security:
        """API key hasher and token signer, derived from ``settings.secret_key`` once."""
        if self._security is None:
            self._security = Security(self.settings.secret_key.get_secret_value())
        return self._security

    @classmethod
    def from_settings(cls, settings: Settings) -> Container:
        engine = create_engine(settings)
        redis = create_redis(settings)
        container = cls(
            settings=settings,
            engine=engine,
            session_factory=create_session_factory(engine),
            redis=redis,
            stream_redis=create_stream_redis(settings),
        )
        container.readiness_checks = {
            "database": container._check_database,
            "redis": container._check_redis,
        }
        return container

    async def _check_database(self) -> None:
        if self.engine is None:
            raise RuntimeError("database not configured")
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def _check_redis(self) -> None:
        if self.redis is None:
            raise RuntimeError("redis not configured")
        if not await ping(self.redis):
            raise RuntimeError("redis ping failed")

    async def aclose(self) -> None:
        if self.redis is not None:
            await self.redis.aclose()
        if self.stream_redis is not None:
            await self.stream_redis.aclose()
        if self.engine is not None:
            await self.engine.dispose()
