"""FastAPI dependencies for authentication and role checks (tasks 4.2.1, 4.2.7).

Use in routes::

    @router.get("/v1/things", dependencies=[require_roles("superadmin", "auditor")])
    async def list_things(admin: CurrentAdmin) -> ...

    @router.post("/v1/actions")
    async def propose(agent: CurrentAgent) -> ...

Any problem (missing header, bad token, revoked key or session, suspended agent, database
error) refuses the request. Nothing here can let a request through on error.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Header, Request

from reinly_server.agents.models import Agent
from reinly_server.auth.principals import AdminPrincipal, AgentPrincipal
from reinly_server.auth.service import AdminAuthService, AgentAuthService
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import ForbiddenError, ReinlyError
from reinly_server.core.security import AuthError, bearer_token


def count_auth_failure(request: Request, kind: str, error: ReinlyError) -> None:
    """Increment ``reinly_auth_failures{kind, reason}``."""
    metrics = getattr(request.app.state, "metrics", None)
    if metrics is not None:
        reason = getattr(error, "reason", error.code.value.lower())
        metrics.auth_failures.labels(kind, reason).inc()


def agent_auth_service(container: ContainerDep, session: SessionDep) -> AgentAuthService:
    return AgentAuthService(session, container.settings, container.security)


def admin_auth_service(container: ContainerDep, session: SessionDep) -> AdminAuthService:
    return AdminAuthService(session, container.settings, container.security)


AgentAuthDep = Annotated[AgentAuthService, Depends(agent_auth_service)]
AdminAuthDep = Annotated[AdminAuthService, Depends(admin_auth_service)]
Authorization = Annotated[str | None, Header(include_in_schema=False)]


async def current_agent_with_record(
    request: Request, service: AgentAuthDep, authorization: Authorization = None
) -> tuple[AgentPrincipal, Agent]:
    try:
        return await service.authenticate(bearer_token(authorization))
    except ReinlyError as error:
        count_auth_failure(request, "agent", error)
        raise


async def current_agent_even_if_stopped(
    request: Request, service: AgentAuthDep, authorization: Authorization = None
) -> tuple[AgentPrincipal, Agent]:
    """Only for ``POST /v1/actions``: a suspended agent's proposal is logged, then blocked."""
    try:
        return await service.authenticate(bearer_token(authorization), allow_stopped=True)
    except ReinlyError as error:
        count_auth_failure(request, "agent", error)
        raise


async def current_agent(
    pair: Annotated[tuple[AgentPrincipal, Agent], Depends(current_agent_with_record)],
) -> AgentPrincipal:
    return pair[0]


async def current_admin(
    request: Request, service: AdminAuthDep, authorization: Authorization = None
) -> AdminPrincipal:
    try:
        return await service.authenticate(bearer_token(authorization))
    except ReinlyError as error:
        count_auth_failure(request, "admin", error)
        raise


CurrentAgent = Annotated[AgentPrincipal, Depends(current_agent)]
CurrentAgentRecord = Annotated[tuple[AgentPrincipal, Agent], Depends(current_agent_with_record)]
CurrentAdmin = Annotated[AdminPrincipal, Depends(current_admin)]
ProposingAgent = Annotated[tuple[AgentPrincipal, Agent], Depends(current_agent_even_if_stopped)]


def require_roles(*roles: str) -> Any:
    """Dependency that allows only admins with one of ``roles`` (OpenAPI ``x-roles``)."""
    allowed = frozenset(roles)
    if not allowed:
        raise ValueError("require_roles needs at least one role")

    async def check(admin: CurrentAdmin) -> AdminPrincipal:
        if admin.role not in allowed:
            raise ForbiddenError(f"requires role: {', '.join(sorted(allowed))}")
        return admin

    checker: Callable[..., Coroutine[Any, Any, AdminPrincipal]] = check
    return Depends(checker)


__all__ = [
    "AdminAuthDep",
    "AgentAuthDep",
    "AuthError",
    "CurrentAdmin",
    "CurrentAgent",
    "CurrentAgentRecord",
    "ProposingAgent",
    "count_auth_failure",
    "require_roles",
]
