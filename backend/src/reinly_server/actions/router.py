"""Action endpoints (OpenAPI tag actions)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated, Any

import jwt
from fastapi import APIRouter, Depends, Header, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.actions.evaluation import Decision
from reinly_server.actions.lifecycle import STATUSES, is_final
from reinly_server.actions.models import ACTION_TYPES, Action, Execution
from reinly_server.actions.quotas import check_quotas
from reinly_server.actions.schemas import (
    ActionDetailOut,
    ActionStatusOut,
    ActionSummaryOut,
    ActionSummaryPage,
    AgentReportedResult,
    DecisionOut,
    ExecutionResultOut,
    ProposeActionRequest,
    TimelineEntryOut,
)
from reinly_server.actions.service import ActionService
from reinly_server.agents.models import Agent
from reinly_server.approvals.service import ApprovalService
from reinly_server.auth.deps import (
    AdminAuthDep,
    AgentAuthDep,
    CurrentAgentRecord,
    ProposingAgent,
    count_auth_failure,
    require_roles,
)
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import ReinlyError, ValidationFailedError
from reinly_server.core.security import ADMIN_AUDIENCE, AuthError, bearer_token
from reinly_server.decision.engine import DecisionEngine
from reinly_server.decision.models import DecisionRecord
from reinly_server.tokens.execution import ExecutionTokenSigner

router = APIRouter(tags=["actions"])

ACTION_ID_PATTERN = r"^act_[0-9A-HJKMNP-TV-Z]{26}$"
ActionIdPath = Annotated[str, Path(pattern=ACTION_ID_PATTERN)]
AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
POLL_INTERVAL_S = 0.5
NOT_YET_FINAL = frozenset({"pending_approval", "executing"})


def action_service(container: ContainerDep, session: SessionDep) -> ActionService:
    # The container may hold a replacement evaluator (tests); otherwise the real engine.
    return ActionService(
        session,
        evaluator=container.evaluator or DecisionEngine(session),
        evaluation_timeout_s=container.settings.evaluation_timeout_ms / 1000,
        gateway=container.gateway_runner(),
        redis=container.redis,
    )


Actions = Annotated[ActionService, Depends(action_service)]


# ------------------------------------------------------------------ response builders


def decision_out(decision: Decision | None) -> DecisionOut | None:
    if decision is None:
        return None
    return DecisionOut(
        outcome=decision.outcome,
        category=decision.category,
        risk_score=decision.risk_score,
        reason_code=decision.reason_code,
        message=decision.message,
        matched_rules=decision.matched_rules,
    )


def result_out(execution: Execution | None) -> ExecutionResultOut | None:
    if execution is None:
        return None
    produced = execution.result or {}
    return ExecutionResultOut(
        source=execution.source,
        status=execution.status,
        started_at=execution.started_at,
        finished_at=execution.finished_at,
        duration_ms=max(
            0, int((execution.finished_at - execution.started_at).total_seconds() * 1000)
        ),
        exit_code=execution.exit_code,
        # The gateway's executors store their output under their own keys: terminal
        # (stdout, stderr, truncated), file read (content), database (rows), HTTP (body).
        # Before 18.19 these were dropped here, so agents in gateway mode never saw what
        # their action returned.
        stdout=produced.get("stdout"),
        stderr=produced.get("stderr"),
        stdout_truncated="stdout" in produced and bool(produced.get("truncated")),
        http_status=execution.http_status,
        response_body=produced.get("body"),
        rows=produced.get("rows"),
        rows_affected=execution.rows_affected,
        content=produced.get("content"),
        error_code=execution.error_code,
        error_message=produced.get("error_message") or produced.get("error"),
    )


async def status_out(
    service: ActionService, action: Action, decision: Decision | None = None
) -> ActionStatusOut:
    return ActionStatusOut(
        action_id=action.id,
        status=action.status,
        reason_code=action.reason_code,
        action_hash=action.action_hash,
        enforcement_mode=action.enforcement_mode,
        received_at=action.received_at,
        decision=decision_out(decision or await service.decision_of(action)),
        approval=await approval_summary(service, action),
        result=result_out(await service.execution_of(action)),
    )


async def approval_summary(service: ActionService, action: Action) -> dict[str, Any] | None:
    """ApprovalSummary for the agent: enough to wait, never the votes or who voted."""
    approvals = ApprovalService(service.session)
    approval = await approvals.for_action(action.id)
    if approval is None:
        return None
    votes = (await approvals.votes([approval.id]))[approval.id]
    return {
        "approval_id": approval.id,
        "status": approval.status,
        "flagged": approval.flagged,
        "required_approvals": approval.required_approvals,
        "approvals_received": sum(1 for v in votes if v.vote == "approve"),
        "expires_at": approval.expires_at.isoformat(),
        "reason": approval.final_reason if approval.status == "rejected" else None,
    }


def http_status_for(action: Action) -> int:
    """202 while waiting for someone else (approval, execution), else 200 (OpenAPI)."""
    return 202 if action.status in NOT_YET_FINAL else 200


def summary_fields(
    action: Action, agent_name: str, decision: Decision | DecisionRecord | None
) -> dict[str, Any]:
    return {
        "action_id": action.id,
        "agent_id": action.agent_id,
        "agent_name": agent_name,
        "type": action.type,
        "resource": action.resource,
        "status": action.status,
        "reason_code": action.reason_code,
        "category": decision.category if decision else None,
        "risk_score": decision.risk_score if decision else None,
        "enforcement_mode": action.enforcement_mode,
        "received_at": action.received_at,
        "completed_at": action.completed_at,
    }


def _json(model: ActionStatusOut, status_code: int) -> JSONResponse:
    return JSONResponse(model.model_dump(mode="json"), status_code=status_code)


# ------------------------------------------------------------------ agent endpoints


@router.post(
    "/v1/actions",
    operation_id="proposeAction",
    summary="Propose an action for governance (and execute it if allowed)",
    response_model=ActionStatusOut,
    responses={202: {"model": ActionStatusOut}},
)
async def propose_action(
    caller: ProposingAgent,
    body: ProposeActionRequest,
    service: Actions,
    container: ContainerDep,
    request: Request,
) -> JSONResponse:
    _, agent = caller
    await check_quotas(container.settings, container.redis, service.session, agent)  # 18.14
    action, decision = await service.propose(agent, body)
    metrics = getattr(request.app.state, "metrics", None)
    if metrics is not None:  # 18.18: decisions by outcome, category and resulting status
        metrics.decisions.labels(
            decision.outcome if decision else "none",
            decision.category if decision else "none",
            action.status,
        ).inc()
    return _json(await status_out(service, action, decision), http_status_for(action))


@router.post(
    "/v1/actions/{action_id}/result",
    operation_id="reportAdvisoryResult",
    summary="Report the result of an action the agent executed itself (advisory mode)",
    response_model=ActionStatusOut,
)
async def report_result(
    caller: CurrentAgentRecord, action_id: ActionIdPath, body: AgentReportedResult, service: Actions
) -> ActionStatusOut:
    action = await service.report_result(caller[1], action_id, body)
    return await status_out(service, action)


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wait_seconds: int = Field(default=30, ge=0, le=30)


@router.post(
    "/v1/actions/{action_id}/execute",
    operation_id="executeApprovedAction",
    summary="Execute an approved action through the gateway (gateway mode)",
    response_model=ActionStatusOut,
    responses={202: {"model": ActionStatusOut}},
)
async def execute_action(
    caller: CurrentAgentRecord,
    action_id: ActionIdPath,
    service: Actions,
    body: ExecuteRequest | None = None,
) -> JSONResponse:
    action = await service.execute(caller[1], action_id)
    return _json(await status_out(service, action), http_status_for(action))


@router.post(
    "/v1/actions/{action_id}/cancel",
    operation_id="cancelAction",
    summary="Cancel a pending, approved or (where supported) executing action",
    response_model=ActionStatusOut,
)
async def cancel_action(
    caller: CurrentAgentRecord, action_id: ActionIdPath, service: Actions
) -> ActionStatusOut:
    action = await service.cancel(caller[1], action_id)
    return await status_out(service, action)


# ------------------------------------------------------------------ shared: agent or admin


async def _caller(
    request: Request,
    agents: AgentAuthDep,
    admins: AdminAuthDep,
    authorization: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> Agent | AdminPrincipal:
    """Agent token → the agent; admin token → the admin. Decided by the token's audience."""
    try:
        token = bearer_token(authorization)
        try:
            audience = jwt.decode(token, options={"verify_signature": False}).get("aud")
        except jwt.PyJWTError as exc:
            raise AuthError(reason="bad_token") from exc
        if audience == ADMIN_AUDIENCE:
            return await admins.authenticate(token)
        return (await agents.authenticate(token))[1]
    except ReinlyError as error:
        count_auth_failure(request, "action-read", error)
        raise


@router.get(
    "/v1/actions/{action_id}",
    operation_id="getAction",
    summary="Action status (agents long-poll with wait_seconds); full detail for dashboard users",
    response_model=ActionStatusOut | ActionDetailOut,
)
async def get_action(
    caller: Annotated[Agent | AdminPrincipal, Depends(_caller)],
    action_id: ActionIdPath,
    service: Actions,
    wait_seconds: Annotated[int, Query(ge=0, le=30)] = 0,
) -> ActionStatusOut | ActionDetailOut:
    if isinstance(caller, AdminPrincipal):  # every dashboard role may see action details
        return await _detail(service, caller.tenant_id, action_id)
    action = await service.get_for_agent(caller, action_id)
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while not is_final(action.status) and asyncio.get_running_loop().time() < deadline:
        before = action.status
        await asyncio.sleep(POLL_INTERVAL_S)
        action = await service.get_for_agent(caller, action_id, fresh=True)
        if action.status != before:
            break
    return await status_out(service, action)


async def _detail(service: ActionService, tenant_id: str, action_id: str) -> ActionDetailOut:
    action, agent_name = await service.get_detail(tenant_id, action_id)
    decision = await service.decision_of(action)
    timeline = [
        TimelineEntryOut(
            at=entry.occurred_at,
            event_type=entry.event_type,
            actor_type=entry.actor_type,
            actor_id=entry.actor_id,
            detail=entry.data,
        )
        for entry in await service.timeline(action)
    ]
    return ActionDetailOut(
        **summary_fields(action, agent_name, decision),
        canonical_action=action.canonical_action,
        action_hash=action.action_hash,
        context=action.context,
        delegation_chain=list(action.delegation_chain),
        decision=decision_out(decision),
        risk_explanation=decision.risk_explanation if decision else None,
        result=result_out(await service.execution_of(action)),
        timeline=timeline,
    )


# ------------------------------------------------------------------ internal


@router.get("/internal/v1/jwks", include_in_schema=False)
async def execution_token_keys(container: ContainerDep) -> dict[str, Any]:
    """Public keys for execution tokens, fetched by the gateway (not a secret)."""
    signer: ExecutionTokenSigner = container.execution_signer
    return signer.jwks()


# ------------------------------------------------------------------ admin list


def _csv(values: list[str] | None) -> list[str]:
    return [v for item in values or [] for v in item.split(",") if v]


@router.get(
    "/v1/actions",
    operation_id="listActions",
    summary="List actions (dashboard feed, audit views)",
    response_model=ActionSummaryPage,
)
async def list_actions(
    admin: AnyAdmin,
    service: Actions,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    agent_id: Annotated[str | None, Query(pattern=r"^agt_[0-9A-HJKMNP-TV-Z]{26}$")] = None,
    status: Annotated[list[str] | None, Query()] = None,
    category: Annotated[list[str] | None, Query()] = None,
    type: Annotated[list[str] | None, Query()] = None,
    session_id: Annotated[str | None, Query(max_length=128)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> ActionSummaryPage:
    statuses, categories, types = _csv(status), _csv(category), _csv(type)
    for name, values, allowed in (
        ("status", statuses, STATUSES),
        ("category", categories, ("LOW", "MEDIUM", "HIGH", "PROHIBITED")),
        ("type", types, ACTION_TYPES),
    ):
        bad = [v for v in values if v not in allowed]
        if bad:
            raise ValidationFailedError(
                f"unknown {name}: {', '.join(bad)}",
                errors=[{"pointer": f"/{name}", "message": "unknown value"}],
            )
    rows, next_cursor = await service.list_actions(
        admin.tenant_id,
        limit=limit,
        cursor=cursor,
        agent_id=agent_id,
        statuses=statuses,
        categories=categories,
        types=types,
        session_id=session_id,
        received_from=from_,
        received_to=to,
        query=q,
    )
    return ActionSummaryPage(
        items=[ActionSummaryOut(**summary_fields(a, name, d)) for a, name, d in rows],
        next_cursor=next_cursor,
    )
