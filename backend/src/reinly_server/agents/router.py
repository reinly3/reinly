"""Agent registry endpoints (OpenAPI tag agents) and ``GET /v1/agents/me`` (agent-auth)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Path, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.agents.models import Agent
from reinly_server.agents.schemas import (
    AGENT_ID_PATTERN,
    KEY_ID_PATTERN,
    AgentCreate,
    AgentCreated,
    AgentOut,
    AgentPage,
    AgentRolesOut,
    AgentSelf,
    AgentStatus,
    AgentUpdate,
    ApiKeyCreated,
    ApiKeyOut,
    KeyCreateRequest,
    ReasonRequest,
    RolesRequest,
)
from reinly_server.agents.service import AgentService
from reinly_server.auth.deps import CurrentAgentRecord, require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import ConflictError
from reinly_server.policies.service import PolicyService

router = APIRouter(tags=["agents"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]
KeyViewer = Annotated[AdminPrincipal, require_roles("superadmin", "auditor")]
AgentIdPath = Annotated[str, Path(pattern=AGENT_ID_PATTERN)]
KeyIdPath = Annotated[str, Path(pattern=KEY_ID_PATTERN)]


def agent_service(container: ContainerDep, session: SessionDep) -> AgentService:
    return AgentService(session, container.security.api_keys)


Agents = Annotated[AgentService, Depends(agent_service)]


@router.get(
    "/v1/agents/me",
    operation_id="getCurrentAgent",
    tags=["agent-auth"],
    summary="The calling agent's identity, status and kill-switch state",
    response_model=AgentSelf,
)
async def get_current_agent(
    caller: CurrentAgentRecord, service: Agents, container: ContainerDep
) -> AgentSelf:
    from reinly_server.killswitch.service import KillSwitchService

    _, agent = caller
    roles = await PolicyService(service.session).roles_of([agent.id])
    stopped = await KillSwitchService(service.session, container.redis).global_engaged(
        agent.tenant_id
    )
    return AgentSelf(
        agent_id=agent.id,
        name=agent.name,
        status=agent.status,
        enforcement_mode=agent.enforcement_mode,
        global_kill_switch_engaged=stopped,
        roles=roles[agent.id],
    )


@router.get("/v1/agents", operation_id="listAgents", response_model=AgentPage)
async def list_agents(
    admin: AnyAdmin,
    service: Agents,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    status: AgentStatus | None = None,
    root_id: Annotated[str | None, Query(pattern=AGENT_ID_PATTERN)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> AgentPage:
    items, next_cursor = await service.list_agents(
        admin.tenant_id, limit=limit, cursor=cursor, status=status, root_id=root_id, query=q
    )
    ids = [a.id for a in items]
    roles = await PolicyService(service.session).roles_of(ids)
    last = await last_actions(service.session, ids)
    return AgentPage(
        items=[AgentOut.of(a, roles[a.id], last.get(a.id)) for a in items], next_cursor=next_cursor
    )


async def last_actions(session: AsyncSession, agent_ids: list[str]) -> dict[str, datetime]:
    """When each agent last proposed an action (uses ix_actions_agent_received)."""
    from reinly_server.actions.models import Action

    if not agent_ids:
        return {}
    rows = await session.execute(
        select(Action.agent_id, func.max(Action.received_at))
        .where(Action.agent_id.in_(agent_ids))
        .group_by(Action.agent_id)
    )
    return {str(agent_id): at for agent_id, at in rows.all() if at is not None}


async def _out(service: AgentService, agent: Agent) -> AgentOut:
    roles = await PolicyService(service.session).roles_of([agent.id])
    last = await last_actions(service.session, [agent.id])
    return AgentOut.of(agent, roles[agent.id], last.get(agent.id))


@router.post(
    "/v1/agents",
    operation_id="registerAgent",
    summary="Register an agent; the API key is returned once",
    status_code=201,
    response_model=AgentCreated,
)
async def register_agent(admin: SuperAdmin, body: AgentCreate, service: Agents) -> AgentCreated:
    agent, key = await service.register(admin, body)
    return AgentCreated(
        agent=await _out(service, agent),
        api_key=ApiKeyCreated.with_secret(key.credential, key.secret),
    )


@router.get("/v1/agents/{agent_id}", operation_id="getAgent", response_model=AgentOut)
async def get_agent(admin: AnyAdmin, agent_id: AgentIdPath, service: Agents) -> AgentOut:
    return await _out(service, await service.get(admin.tenant_id, agent_id))


@router.patch("/v1/agents/{agent_id}", operation_id="updateAgent", response_model=AgentOut)
async def update_agent(
    admin: SuperAdmin, agent_id: AgentIdPath, body: AgentUpdate, service: Agents
) -> AgentOut:
    return await _out(service, await service.update(admin, agent_id, body))


@router.delete(
    "/v1/agents/{agent_id}",
    operation_id="deactivateAgent",
    summary="Permanently deactivate (agents are never hard-deleted; history is kept)",
    response_model=AgentOut,
)
async def deactivate_agent(
    admin: SuperAdmin,
    agent_id: AgentIdPath,
    body: ReasonRequest,
    service: Agents,
    container: ContainerDep,
) -> AgentOut:
    from reinly_server.killswitch.service import KillSwitchService
    from reinly_server.tokens.client import cancel_in_flight

    agent = await service.deactivate(admin, agent_id, body.reason)
    stopped = service.last_stopped
    await KillSwitchService(service.session, container.redis).after_suspend(
        admin, stopped, body.reason
    )
    await service.session.commit()
    runner = container.gateway_runner()
    if runner is not None:
        await cancel_in_flight(runner, admin.tenant_id, stopped)
    return await _out(service, agent)


@router.put(
    "/v1/agents/{agent_id}/roles",
    operation_id="setAgentRoles",
    summary="Replace the agent's roles",
    response_model=AgentRolesOut,
)
async def set_agent_roles(
    admin: SuperAdmin, agent_id: AgentIdPath, body: RolesRequest, service: Agents
) -> AgentRolesOut:
    agent = await service.get(admin.tenant_id, agent_id, lock=True)
    if agent.status == "deactivated":
        raise ConflictError("a deactivated agent can't be changed")
    warnings = await PolicyService(service.session).set_agent_roles(
        admin.tenant_id, admin.user_id, agent, body.roles
    )
    return AgentRolesOut(agent=await _out(service, agent), warnings=warnings)


@router.get(
    "/v1/agents/{agent_id}/keys", operation_id="listAgentKeys", response_model=list[ApiKeyOut]
)
async def list_agent_keys(
    admin: KeyViewer, agent_id: AgentIdPath, service: Agents
) -> list[ApiKeyOut]:
    return [ApiKeyOut.of(k) for k in await service.list_keys(admin.tenant_id, agent_id)]


@router.post(
    "/v1/agents/{agent_id}/keys",
    operation_id="createAgentKey",
    summary="Create (rotate) an API key; optionally revoke existing keys after an overlap",
    status_code=201,
    response_model=ApiKeyCreated,
)
async def create_agent_key(
    admin: SuperAdmin,
    agent_id: AgentIdPath,
    service: Agents,
    body: Annotated[KeyCreateRequest | None, Body()] = None,
) -> ApiKeyCreated:
    key = await service.create_key(admin, agent_id, body or KeyCreateRequest())
    return ApiKeyCreated.with_secret(key.credential, key.secret)


@router.delete(
    "/v1/agents/{agent_id}/keys/{key_id}",
    operation_id="revokeAgentKey",
    status_code=204,
    response_class=Response,
)
async def revoke_agent_key(
    admin: SuperAdmin, agent_id: AgentIdPath, key_id: KeyIdPath, service: Agents
) -> Response:
    await service.revoke_key(admin, agent_id, key_id)
    return Response(status_code=204)
