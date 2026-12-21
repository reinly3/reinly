"""FastAPI dependencies (task 3.1.5).

Use the ``Annotated`` aliases in route signatures::

    @router.get("/things/{thing_id}")
    async def get_thing(thing_id: str, session: SessionDep) -> ThingOut: ...

``get_session`` gives one transaction per request: commit when the handler returns and
before the response is sent, roll back if it raises. If the database is not configured or
not reachable, the request fails with ``503 GOVERNANCE_UNAVAILABLE``; it never continues
without the database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.config import Settings
from reinly_server.core.container import Container
from reinly_server.core.errors import GovernanceUnavailableError


def get_container(request: Request) -> Container:
    container = getattr(request.app.state, "container", None)
    if not isinstance(container, Container):
        raise GovernanceUnavailableError("service is starting up")
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_settings_dep(container: ContainerDep) -> Settings:
    return container.settings


async def get_session(container: ContainerDep) -> AsyncIterator[AsyncSession]:
    if container.session_factory is None:
        raise GovernanceUnavailableError("database not configured")
    async with container.session_factory() as session:
        try:
            yield session
            await session.commit()
        except (OperationalError, DBAPIError, OSError, TimeoutError) as exc:
            # Unreachable, timed out or failing database: refuse (fail closed), never proceed.
            await session.rollback()
            raise GovernanceUnavailableError("database unavailable") from exc
        except BaseException:
            await session.rollback()
            raise


def get_redis(container: ContainerDep) -> Redis:
    if container.redis is None:
        raise GovernanceUnavailableError("redis not configured")
    return container.redis


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
# scope="function": commit (or roll back) *before* the response is sent. With FastAPI's default
# request scope the commit ran after the client already had its answer, so a client could act
# on state that wasn't committed yet (e.g. use a new session token and get a 401), and a commit
# that failed was still answered with success. A failed commit must never look like success.
SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]
RedisDep = Annotated[Redis, Depends(get_redis)]
