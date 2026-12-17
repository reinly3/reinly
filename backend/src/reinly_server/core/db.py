"""Database engine, ORM base and naming conventions (task 3.1.4).

SQLAlchemy 2.0 (async, asyncpg). All Reinly tables live in the ``reinly`` schema
(docs/architecture/database/schema.sql). Constraint names follow a fixed convention so
Alembic migrations are deterministic.

Every connection sets ``statement_timeout`` (default 2 s, the decision-path budget in
04-failure-modes.md): a slow query fails, and callers fail closed.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, MetaData, Text, func
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from reinly_server.core.config import Settings

SCHEMA = "reinly"

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for all control-plane tables."""

    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)


class IdModel(Base):
    """Tables keyed by a prefixed ULID text ID (``core.ids``)."""

    __abstract__ = True

    id: Mapped[str] = mapped_column(Text, primary_key=True)


class CreatedAtMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the async engine. It connects lazily: nothing touches the DB here."""
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        pool_pre_ping=True,
        connect_args={
            "timeout": 5,
            "server_settings": {
                "application_name": settings.service_name,
                "statement_timeout": str(settings.db_statement_timeout_ms),
            },
        },
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
