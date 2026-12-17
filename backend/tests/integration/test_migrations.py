from __future__ import annotations

import asyncio

from alembic import command
from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from reinly_server.core.config import load_settings

from .conftest import alembic_config


def _reinly_tables() -> set[str]:
    def table_names(conn: Connection) -> set[str]:
        return set(inspect(conn).get_table_names(schema="reinly"))

    async def inner() -> set[str]:
        engine = create_async_engine(load_settings().database_url.get_secret_value())
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(table_names)
        finally:
            await engine.dispose()

    return asyncio.run(inner())


def test_upgrade_downgrade_upgrade() -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    assert "tenants" in _reinly_tables()
    command.downgrade(cfg, "base")
    assert "tenants" not in _reinly_tables()
    command.upgrade(cfg, "head")
    assert "tenants" in _reinly_tables()
