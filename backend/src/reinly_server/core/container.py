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
from typing import TYPE_CHECKING

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from reinly_server.core.config import Settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis, ping
from reinly_server.core.security import Security

if TYPE_CHECKING:
    from reinly_server.actions.evaluation import Evaluator
    from reinly_server.audit.chain import CheckpointSigner

logger = logging.getLogger("reinly.container")

ReadinessCheck = Callable[[], Awaitable[None]]


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None
    redis: Redis | None = None
    readiness_checks: dict[str, ReadinessCheck] = field(default_factory=dict)
    evaluator: Evaluator | None = None  # None: the decision engine (Phase 8); tests replace it
    _security: Security | None = field(default=None, init=False, repr=False)
    _checkpoint_signer: CheckpointSigner | None = field(default=None, init=False, repr=False)

    @property
    def checkpoint_signer(self) -> CheckpointSigner:
        """Ed25519 key that signs audit checkpoints, derived from ``settings.secret_key``."""
        if self._checkpoint_signer is None:
            from reinly_server.audit.chain import CheckpointSigner

            self._checkpoint_signer = CheckpointSigner(self.settings.secret_key.get_secret_value())
        return self._checkpoint_signer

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
        if self.engine is not None:
            await self.engine.dispose()
