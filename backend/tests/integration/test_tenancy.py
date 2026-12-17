from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.errors import ConflictError, NotFoundError, ValidationFailedError
from reinly_server.core.ids import is_valid_id
from reinly_server.tenancy.repository import TenantRepository
from reinly_server.tenancy.service import TenantService


def _name() -> str:
    return f"tenant-{uuid.uuid4().hex[:8]}"


async def test_create_and_get(session: AsyncSession) -> None:
    service = TenantService(session)
    tenant = await service.create(f"  {_name()}  ")
    assert is_valid_id(tenant.id, "ten")
    assert tenant.name == tenant.name.strip()
    assert (await service.get(tenant.id)).name == tenant.name
    assert tenant.created_at is not None


async def test_duplicate_name_conflicts(session: AsyncSession) -> None:
    service = TenantService(session)
    name = _name()
    await service.create(name)
    with pytest.raises(ConflictError):
        await service.create(name)


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201])
async def test_invalid_name(session: AsyncSession, bad: str) -> None:
    with pytest.raises(ValidationFailedError):
        await TenantService(session).create(bad)


async def test_missing_tenant(session: AsyncSession) -> None:
    with pytest.raises(NotFoundError):
        await TenantService(session).get("ten_01JFAKETENANT0000000000000")


async def test_keyset_pagination(session: AsyncSession) -> None:
    service = TenantService(session)
    created = sorted([(await service.create(_name())).id for _ in range(3)])
    repo = TenantRepository(session)
    first = await repo.list_page(limit=200)
    ids = [t.id for t in first]
    assert ids == sorted(ids)
    after = await repo.list_page(after_id=created[0], limit=200)
    assert created[0] not in [t.id for t in after]
    assert created[1] in [t.id for t in after]


async def test_database_rejects_malformed_ids(session: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        await session.execute(text("INSERT INTO reinly.tenants (id, name) VALUES ('bad-id', 'x')"))
