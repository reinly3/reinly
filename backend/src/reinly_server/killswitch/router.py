"""Kill switch API (11.2, 11.3, 11.10): suspend/resume one agent, global stop/release."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.agents.router import AgentIdPath, Agents, _out
from reinly_server.agents.schemas import AgentOut, ReasonRequest
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.container import Container
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.killswitch.service import CONFIRMATION, KillSwitchService
from reinly_server.tokens.client import cancel_in_flight

router = APIRouter(tags=["kill-switch"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]


def kill_switch(session: SessionDep, container: ContainerDep) -> KillSwitchService:
    return KillSwitchService(session, container.redis)


KillSwitch = Annotated[KillSwitchService, Depends(kill_switch)]


class SuspendedAgentOut(BaseModel):
    agent_id: str
    name: str
    reason: str
    since: datetime
    cascade_from: str | None = None


class KillSwitchStateOut(BaseModel):
    global_engaged: bool
    global_reason: str | None = None
    global_changed_by: str | None = None
    global_changed_at: datetime | None = None
    suspended_agents: list[SuspendedAgentOut]


class GlobalStopRequest(BaseModel):
    """US-KILL-02 AC1: a reason and a typed confirmation (the dashboard adds a second click)."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)
    confirmation: Literal["STOP ALL AGENTS"]


async def _state(service: KillSwitchService, tenant_id: str) -> KillSwitchStateOut:
    state = await service.global_state(tenant_id)
    return KillSwitchStateOut(
        global_engaged=state.engaged,
        global_reason=state.reason,
        global_changed_by=state.changed_by,
        global_changed_at=state.changed_at,
        suspended_agents=[
            SuspendedAgentOut(**a) for a in await service.suspended_agents(tenant_id)
        ],
    )


async def _cancel(container: Container, tenant_id: str, agent_ids: list[str] | None) -> None:
    runner = container.gateway_runner()
    if runner is not None:
        await cancel_in_flight(runner, tenant_id, agent_ids)


@router.get("/v1/kill-switch", operation_id="getKillSwitchState", response_model=KillSwitchStateOut)
async def get_state(admin: AnyAdmin, service: KillSwitch) -> KillSwitchStateOut:
    return await _state(service, admin.tenant_id)


@router.post(
    "/v1/kill-switch/global/engage",
    operation_id="engageGlobalKillSwitch",
    summary="Emergency stop: every agent of the tenant",
    response_model=KillSwitchStateOut,
)
async def engage(
    admin: SuperAdmin, body: GlobalStopRequest, service: KillSwitch, container: ContainerDep
) -> KillSwitchStateOut:
    assert body.confirmation == CONFIRMATION  # noqa: S101 - enforced by the Literal type
    agent_ids = await service.engage_global(admin, body.reason)
    await service.session.commit()
    await service.after_engage_commit(admin.tenant_id)
    await _cancel(container, admin.tenant_id, None)
    del agent_ids
    return await _state(service, admin.tenant_id)


@router.post(
    "/v1/kill-switch/global/release",
    operation_id="releaseGlobalKillSwitch",
    response_model=KillSwitchStateOut,
)
async def release(
    admin: SuperAdmin, body: ReasonRequest, service: KillSwitch
) -> KillSwitchStateOut:
    await service.release_global(admin, body.reason)
    await service.session.commit()
    await service.after_release_commit(admin.tenant_id)
    return await _state(service, admin.tenant_id)


@router.post(
    "/v1/agents/{agent_id}/suspend",
    operation_id="suspendAgent",
    summary="Suspend an agent (and its descendants)",
    response_model=AgentOut,
)
async def suspend(
    admin: SuperAdmin,
    agent_id: AgentIdPath,
    body: ReasonRequest,
    agents: Agents,
    service: KillSwitch,
    container: ContainerDep,
) -> AgentOut:
    agent = await agents.suspend(admin, agent_id, body.reason)
    stopped = agents.last_stopped
    await service.after_suspend(admin, stopped, body.reason)
    await agents.session.commit()
    await _cancel(container, admin.tenant_id, stopped)
    return await _out(agents, agent)


@router.post(
    "/v1/agents/{agent_id}/resume",
    operation_id="resumeAgent",
    summary="Resume one agent (descendants stay suspended)",
    response_model=AgentOut,
)
async def resume(
    admin: SuperAdmin, agent_id: AgentIdPath, body: ReasonRequest, agents: Agents,
    service: KillSwitch,
) -> AgentOut:  # fmt: skip
    agent = await agents.resume(admin, agent_id, body.reason)
    await service.after_resume(admin, agent.id, body.reason)
    return await _out(agents, agent)
