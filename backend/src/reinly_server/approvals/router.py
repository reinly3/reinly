"""Approval API (9.5-9.8, 9.11): list, detail, approve, reject."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.approvals.service import (
    ApprovalService,
    ApprovalView,
    confirmation_phrase,
)
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import ContainerDep, SessionDep

router = APIRouter(tags=["approvals"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
Decider = Annotated[AdminPrincipal, require_roles("superadmin", "approver")]
ApprovalIdPath = Annotated[str, Path(pattern=r"^apr_[0-9A-HJKMNP-TV-Z]{26}$")]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired", "cancelled", "consumed"]


def approval_service(session: SessionDep) -> ApprovalService:
    return ApprovalService(session)


Approvals = Annotated[ApprovalService, Depends(approval_service)]


class ApprovalListItemOut(BaseModel):
    approval_id: str
    action_id: str
    agent_id: str
    agent_name: str
    type: str
    resource: str
    category: str
    risk_score: int
    flagged: bool
    status: ApprovalStatus
    required_approvals: int
    approvals_received: int
    created_at: datetime
    expires_at: datetime


class VoteOut(BaseModel):
    user_id: str
    vote: Literal["approve", "reject"]
    reason: str
    decided_at: datetime


class ApprovalDetailOut(ApprovalListItemOut):
    canonical_action: dict[str, Any]
    action_hash: str
    confirmation_hint: str
    context: dict[str, Any]
    decision: dict[str, Any]
    risk_explanation: dict[str, Any]
    outside_agent_roles: bool
    forbid_owner_approval: bool
    you_can_decide: bool
    votes: list[VoteOut]
    reason: str | None = None


class ApprovalPageOut(BaseModel):
    items: list[ApprovalListItemOut]
    next_cursor: str | None


class VoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=2000)
    confirmation: str | None = Field(default=None, max_length=64)


def _item(view: ApprovalView) -> dict[str, Any]:
    approval, action = view.approval, view.action
    return {
        "approval_id": approval.id,
        "action_id": action.id,
        "agent_id": action.agent_id,
        "agent_name": view.agent_name,
        "type": action.type,
        "resource": action.resource,
        "category": view.category,
        "risk_score": view.risk_score,
        "flagged": approval.flagged,
        "status": approval.status,
        "required_approvals": approval.required_approvals,
        "approvals_received": view.approvals_received,
        "created_at": approval.created_at,
        "expires_at": approval.expires_at,
    }


async def _detail(
    service: ApprovalService, view: ApprovalView, actor: AdminPrincipal
) -> ApprovalDetailOut:
    from reinly_server.actions.service import ActionService

    decision = await ActionService(service.session).decision_of(view.action)
    approval = view.approval
    return ApprovalDetailOut(
        **_item(view),
        # The stored canonical payload is what executes; the agent's context is untrusted
        # and shown separately (T-10).
        canonical_action=view.action.canonical_action,
        action_hash=approval.action_hash,
        confirmation_hint=confirmation_phrase(approval.action_hash),
        context=view.action.context,
        decision={
            "outcome": decision.outcome,
            "category": decision.category,
            "risk_score": decision.risk_score,
            "reason_code": decision.reason_code,
            "message": decision.message,
            "matched_rules": decision.matched_rules,
        }
        if decision
        else {},
        risk_explanation=decision.risk_explanation if decision else {},
        outside_agent_roles=approval.outside_agent_roles,
        forbid_owner_approval=approval.forbid_owner_approval,
        you_can_decide=service.can_decide(view, actor),
        votes=[
            VoteOut(user_id=v.user_id, vote=v.vote, reason=v.reason or "", decided_at=v.decided_at)
            for v in view.votes
        ],
        reason=approval.final_reason,
    )


@router.get("/v1/approvals", operation_id="listApprovals", response_model=ApprovalPageOut)
async def list_approvals(
    admin: AnyAdmin,
    service: Approvals,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    status: ApprovalStatus = "pending",
    flagged: bool | None = None,
    agent_id: Annotated[str | None, Query(pattern=r"^agt_[0-9A-HJKMNP-TV-Z]{26}$")] = None,
) -> ApprovalPageOut:
    views, next_cursor = await service.list(
        admin.tenant_id, status=status, flagged=flagged, agent_id=agent_id, limit=limit,
        cursor=cursor,
    )  # fmt: skip
    return ApprovalPageOut(
        items=[ApprovalListItemOut(**_item(v)) for v in views], next_cursor=next_cursor
    )


@router.get(
    "/v1/approvals/{approval_id}", operation_id="getApproval", response_model=ApprovalDetailOut
)
async def get_approval(
    admin: AnyAdmin, approval_id: ApprovalIdPath, service: Approvals
) -> ApprovalDetailOut:
    return await _detail(service, await service.get(admin.tenant_id, approval_id), admin)


@router.post(
    "/v1/approvals/{approval_id}/approve",
    operation_id="approveApproval",
    response_model=ApprovalDetailOut,
)
async def approve(
    admin: Decider,
    approval_id: ApprovalIdPath,
    body: VoteRequest,
    service: Approvals,
    container: ContainerDep,
) -> ApprovalDetailOut:
    view = await service.vote(admin, approval_id, "approve", body.reason, body.confirmation)
    action = view.action
    runner = container.gateway_runner()
    if (
        view.approval.status == "approved"
        and action.auto_execute_on_approval
        and action.enforcement_mode == "gateway"
        and runner is not None
    ):
        from reinly_server.actions.service import ActionService

        actions = ActionService(service.session, gateway=runner)
        locked = await actions.get_for_tenant(action.tenant_id, action.id, lock=True)
        await actions.execute_approved(locked)
        view = await service.get(admin.tenant_id, approval_id)
    return await _detail(service, view, admin)


@router.post(
    "/v1/approvals/{approval_id}/reject",
    operation_id="rejectApproval",
    response_model=ApprovalDetailOut,
)
async def reject(
    admin: Decider, approval_id: ApprovalIdPath, body: VoteRequest, service: Approvals
) -> ApprovalDetailOut:
    view = await service.vote(admin, approval_id, "reject", body.reason, body.confirmation)
    return await _detail(service, view, admin)
