"""Integration tests: need PostgreSQL and Redis (``docker compose up -d postgres redis``).

Connection settings come from REINLY_DATABASE_URL / REINLY_REDIS_URL. The database is
migrated to head once per session.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.config import Settings, load_settings
from reinly_server.core.container import Container

BACKEND_DIR = Path(__file__).resolve().parents[2]


def alembic_config() -> Config:
    return Config(str(BACKEND_DIR / "alembic.ini"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # This hook sees every collected item, so only mark the ones in this directory.
    here = Path(__file__).resolve().parent
    for item in items:
        if here in item.path.resolve().parents:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    command.upgrade(alembic_config(), "head")


@pytest.fixture
def integration_settings() -> Settings:
    return load_settings(env="test")


@pytest.fixture
async def container(integration_settings: Settings) -> AsyncIterator[Container]:
    container = Container.from_settings(integration_settings)
    try:
        yield container
    finally:
        await container.aclose()


@pytest.fixture
async def session(container: Container) -> AsyncIterator[AsyncSession]:
    assert container.session_factory is not None
    async with container.session_factory() as session:
        yield session
        await session.rollback()
