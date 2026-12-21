from __future__ import annotations

import asyncio

import pytest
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


def test_constraint_names_match_the_models() -> None:
    """Migrations must produce the constraint names the ORM naming convention expects."""
    from sqlalchemy import CheckConstraint, PrimaryKeyConstraint

    from reinly_server.models import Base

    def constraint_names(conn: Connection) -> set[str]:
        insp = inspect(conn)
        names = {c["name"] for c in insp.get_check_constraints("tenants", schema="reinly")}
        pk = insp.get_pk_constraint("tenants", schema="reinly")["name"]
        return {n for n in (*names, pk) if n}

    async def inner() -> set[str]:
        engine = create_async_engine(load_settings().database_url.get_secret_value())
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(constraint_names)
        finally:
            await engine.dispose()

    table = Base.metadata.tables["reinly.tenants"]
    expected = {
        str(c.name)
        for c in table.constraints
        if isinstance(c, CheckConstraint | PrimaryKeyConstraint) and c.name
    }
    assert expected == {"pk_tenants", "ck_tenants_id_format"}
    assert asyncio.run(inner()) == expected


PHASE_4_TABLES = ("users", "user_sessions", "agents", "agent_credentials")
COST_TABLES = ("model_pricing", "llm_usage", "agent_budgets", "budget_alerts")  # 0011
ANALYTICS_TABLES = ("alert_rules", "alert_events", "report_runs", "analytics_refresh")  # 0012
INTEGRATION_TABLES = ("users", "slack_messages", "export_cursors")  # 0013


@pytest.mark.parametrize(
    "tables",
    [PHASE_4_TABLES, COST_TABLES, ANALYTICS_TABLES, INTEGRATION_TABLES],
    ids=["phase-4", "costs", "analytics", "integrations"],
)
def test_constraint_and_index_names_match_the_models(tables: tuple[str, ...]) -> None:
    """Migrations must produce the constraint and index names the models declare."""
    from sqlalchemy import (
        CheckConstraint,
        ForeignKeyConstraint,
        PrimaryKeyConstraint,
        UniqueConstraint,
    )

    from reinly_server.models import Base

    def database_names(conn: Connection) -> dict[str, set[str]]:
        insp = inspect(conn)
        result: dict[str, set[str]] = {}
        for table in tables:
            names = {c["name"] for c in insp.get_check_constraints(table, schema="reinly")}
            names |= {c["name"] for c in insp.get_unique_constraints(table, schema="reinly")}
            names |= {c["name"] for c in insp.get_foreign_keys(table, schema="reinly")}
            names |= {i["name"] for i in insp.get_indexes(table, schema="reinly")}
            names.add(insp.get_pk_constraint(table, schema="reinly")["name"])
            result[table] = {n for n in names if n}
        return result

    async def inner() -> dict[str, set[str]]:
        engine = create_async_engine(load_settings().database_url.get_secret_value())
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(database_names)
        finally:
            await engine.dispose()

    actual = asyncio.run(inner())
    for name in tables:
        table = Base.metadata.tables[f"reinly.{name}"]
        expected = {
            str(c.name)
            for c in table.constraints
            if isinstance(
                c, CheckConstraint | PrimaryKeyConstraint | UniqueConstraint | ForeignKeyConstraint
            )
            and c.name
        }
        expected |= {str(i.name) for i in table.indexes if i.name}
        assert expected <= actual[name], (name, sorted(expected - actual[name]))
        # The inspector may also list the indexes behind unique and primary key constraints.
        extra = actual[name] - expected
        assert all(n.startswith(("uq_", "pk_")) for n in extra), (name, sorted(extra))
