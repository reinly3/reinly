"""Base repository and service layers (task 3.1.5).

* A **repository** wraps data access for one table. It takes an ``AsyncSession`` and
  never commits: the caller owns the transaction.
* A **service** holds the business rules of one module, uses repositories, and is the
  only thing routes talk to. Modules must not reach into each other's repositories
  (ADR-0004: modular monolith); they call each other's services.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.db import IdModel
from reinly_server.core.errors import NotFoundError

ModelT = TypeVar("ModelT", bound=IdModel)

MAX_PAGE_SIZE = 200


class Repository(Generic[ModelT]):
    """Generic CRUD for tables keyed by a prefixed text ID."""

    model: type[ModelT]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, entity_id: str) -> ModelT | None:
        return await self.session.get(self.model, entity_id)

    async def get_or_raise(self, entity_id: str) -> ModelT:
        entity = await self.get(entity_id)
        if entity is None:
            raise NotFoundError(f"{self.model.__name__} {entity_id} not found")
        return entity

    async def add(self, entity: ModelT) -> ModelT:
        self.session.add(entity)
        await self.session.flush()
        return entity

    async def list_page(self, *, limit: int = 50, after_id: str | None = None) -> Sequence[ModelT]:
        """Keyset pagination by ID (IDs are time-ordered ULIDs)."""
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        stmt = select(self.model).order_by(self.model.id).limit(limit)
        if after_id is not None:
            stmt = stmt.where(self.model.id > after_id)
        result = await self.session.scalars(stmt)
        return result.all()


class Service:
    """Base for module services: one unit of work (session) per instance."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
