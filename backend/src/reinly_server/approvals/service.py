"""Approvals (9.1-9.11, 9.14; ADR-0006).

An approval authorises **exactly one action, exactly as shown, exactly once**:

* It is created with the decision (MEDIUM/HIGH) and bound to the stored action's hash plus
  a random 128-bit nonce. The expiry comes from the policy (default 30 minutes).
* Votes: only approvers and superadmins (checked by the router); no vote by the agent's
  owner when ``forbid_owner_approval`` (always on for flagged approvals); one vote per
  user; flagged approvals need the confirmation phrase (first 8 hex characters of the
  hash) and may need up to 3 approvers. Every vote is stored and audited.
* Any reject rejects. Approving re-checks the stored action's hash and the agent's status.
* Using an approval (:meth:`ApprovalService.consume`) re-checks everything again and moves
  it ``approved -> consumed`` with a conditional update, so a second use fails.
* The sweeper expires approvals past their TTL (and approved-but-unused ones), and rejects
  pending approvals of agents that are no longer active.

Every failure on these paths denies: a broken binding means the action does not run.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.canonical import action_hash
from reinly_server.actions.evaluation import Decision
from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval, ApprovalDecision
from reinly_server.audit.service import ActorType, AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    NotFoundError,
    ReinlyError,
    ValidationFailedError,
)
from reinly_server.core.ids import new_id
from reinly_server.core.repository import MAX_PAGE_SIZE, Service
from reinly_server.events.service import EventService

DEFAULT_TTL_MINUTES = 30
MAX_TTL_MINUTES = 7 * 24 * 60
DECIDING_ROLES = frozenset({"superadmin", "approver"})


class ApprovalAlreadyDecidedError(ConflictError):
    code = ErrorCode.APPROVAL_ALREADY_DECIDED


class SelfApprovalError(ReinlyError):
    code = ErrorCode.APPROVAL_SELF_FORBIDDEN


class ConfirmationMismatchError(ReinlyError):
    code = ErrorCode.APPROVAL_CONFIRMATION_MISMATCH


class ApprovalNotUsableError(ReinlyError):
    """The approval can't authorise execution (any reason). Callers must not execute."""

    code = ErrorCode.ACTION_NOT_EXECUTABLE


def _now() -> datetime:
    return datetime.now(UTC)


def confirmation_phrase(hash_value: str) -> str:
    """What an approver types for a flagged approval: the first 8 hex characters."""
    return hash_value.removeprefix("sha256:")[:8]


def encode_cursor(approval_id: str) -> str:
    return base64.urlsafe_b64encode(approval_id.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        return base64.urlsafe_b64decode(padded.encode()).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise ValidationFailedError("invalid cursor") from error


@dataclass
class ApprovalView:
    approval: Approval
    action: Action
    agent_name: str
    agent_owner_id: str
    category: str
    risk_score: int
    votes: list[ApprovalDecision] = field(default_factory=list)

    @property
    def approvals_received(self) -> int:
        return sum(1 for v in self.votes if v.vote == "approve")


async def create_approval(
    session: AsyncSession, action: Action, decision: Decision, agent_owner_id: str | None = None
) -> Approval:
    """Called by the action service when a decision needs approval (9.2, 9.3)."""
    if decision.decision_id is None:
        raise ValueError("an approval needs a stored decision")  # fail closed upstream
    options = decision.approval or {}
    flagged = bool(options.get("flagged")) or decision.outcome == "require_flagged_approval"
    # 08 §5 (open question): an approval that goes beyond the agent's roles is allowed but
    # always treated as flagged, so the approver sees it and must confirm.
    if decision.outside_agent_roles:
        flagged = True
    required = max(1, min(3, int(options.get("min_approvers", 1) or 1)))
    ttl = int(options.get("ttl_minutes", DEFAULT_TTL_MINUTES) or DEFAULT_TTL_MINUTES)
    ttl = max(1, min(MAX_TTL_MINUTES, ttl))
    now = _now()
    approval = Approval(
        id=new_id("apr"),
        tenant_id=action.tenant_id,
        action_id=action.id,
        decision_id=decision.decision_id,
        action_hash=action.action_hash,
        nonce=secrets.token_bytes(16),
        status="pending",
        flagged=flagged,
        required_approvals=required,
        forbid_owner_approval=bool(options.get("forbid_owner_approval")) or flagged,
        outside_agent_roles=decision.outside_agent_roles,
        created_at=now,
        expires_at=now + timedelta(minutes=ttl),
        decided_at=None,
        consumed_at=None,
        final_reason=None,
    )
    session.add(approval)
    await session.flush()
    await AuditService(session).record(
        tenant_id=action.tenant_id,
        event_type="approval.requested",
        actor_type="system",
        actor_id="decision-engine",
        subject_type="approval",
        subject_id=approval.id,
        data={
            "action_id": action.id,
            "action_hash": approval.action_hash,
            "category": decision.category,
            "flagged": flagged,
            "required_approvals": required,
            "forbid_owner_approval": approval.forbid_owner_approval,
            "outside_agent_roles": approval.outside_agent_roles,
            "expires_at": approval.expires_at.isoformat(),
        },
    )
    await EventService(session).emit(
        tenant_id=action.tenant_id,
        event_type="approval.requested",
        agent_id=action.agent_id,
        occurred_at=now,
        data={
            "approval_id": approval.id,
            "action_id": action.id,
            "agent_id": action.agent_id,
            "category": decision.category,
            "flagged": flagged,
            "required_approvals": required,
            "expires_at": approval.expires_at.isoformat(),
        },
    )
    return approval


class ApprovalService(Service):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)
        self.audit = AuditService(session)
        self.events = EventService(session)

    # ================================================================ reading

    async def for_action(self, action_id: str) -> Approval | None:
        return await self.session.scalar(select(Approval).where(Approval.action_id == action_id))

    async def votes(self, approval_ids: Sequence[str]) -> dict[str, list[ApprovalDecision]]:
        out: dict[str, list[ApprovalDecision]] = {a: [] for a in approval_ids}
        if not approval_ids:
            return out
        rows = await self.session.scalars(
            select(ApprovalDecision)
            .where(ApprovalDecision.approval_id.in_(list(approval_ids)))
            .order_by(ApprovalDecision.decided_at, ApprovalDecision.id)
        )
        for vote in rows:
            out[vote.approval_id].append(vote)
        return out

    def _base_query(self, tenant_id: str) -> Any:
        from reinly_server.decision.models import DecisionRecord

        return (
            select(Approval, Action, Agent.name, Agent.owner_user_id, DecisionRecord)
            .join(Action, Action.id == Approval.action_id)
            .join(Agent, Agent.id == Action.agent_id)
            .join(DecisionRecord, DecisionRecord.id == Approval.decision_id)
            .where(Approval.tenant_id == tenant_id)
        )

    async def list(
        self,
        tenant_id: str,
        *,
        status: str,
        flagged: bool | None,
        agent_id: str | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[ApprovalView], str | None]:
        from reinly_server.decision.models import DecisionRecord

        await self.expire_due(tenant_id)  # never show something as pending that has expired
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        stmt = self._base_query(tenant_id).where(Approval.status == status)
        if flagged is not None:
            stmt = stmt.where(Approval.flagged.is_(flagged))
        if agent_id:
            stmt = stmt.where(Action.agent_id == agent_id)
        if cursor:
            stmt = stmt.where(Approval.id < decode_cursor(cursor))
        stmt = stmt.order_by(Approval.id.desc()).limit(limit + 1)
        rows = (await self.session.execute(stmt)).all()
        page = rows[:limit]
        votes = await self.votes([r[0].id for r in page])
        views = []
        for approval, action, name, owner, record in page:
            assert isinstance(record, DecisionRecord)  # noqa: S101 - join guarantees it
            views.append(
                ApprovalView(approval, action, str(name), str(owner), record.category,
                             record.risk_score, votes[approval.id])
            )  # fmt: skip
        next_cursor = encode_cursor(page[-1][0].id) if len(rows) > limit and page else None
        return views, next_cursor

    async def get(self, tenant_id: str, approval_id: str, *, lock: bool = False) -> ApprovalView:
        stmt = self._base_query(tenant_id).where(Approval.id == approval_id)
        if lock:
            stmt = stmt.with_for_update(of=Approval).execution_options(populate_existing=True)
        row = (await self.session.execute(stmt)).first()
        if row is None:
            raise NotFoundError(f"approval {approval_id} not found")
        approval, action, name, owner, record = row
        votes = await self.votes([approval.id])
        return ApprovalView(approval, action, str(name), str(owner), record.category,
                            record.risk_score, votes[approval.id])  # fmt: skip

    @staticmethod
    def can_decide(view: ApprovalView, actor: AdminPrincipal) -> bool:
        if actor.role not in DECIDING_ROLES or view.approval.status != "pending":
            return False
        if view.approval.forbid_owner_approval and view.agent_owner_id == actor.user_id:
            return False
        return all(v.user_id != actor.user_id for v in view.votes)

    # ================================================================ voting

    async def vote(
        self,
        actor: AdminPrincipal,
        approval_id: str,
        vote: str,
        reason: str,
        confirmation: str | None,
    ) -> ApprovalView:
        if actor.role not in DECIDING_ROLES:
            raise ForbiddenError("only approvers and superadmins can decide")
        view = await self.get(actor.tenant_id, approval_id, lock=True)
        approval, action = view.approval, view.action
        now = _now()
        if approval.status == "pending" and approval.expires_at <= now:
            await self._expire(approval, action)
        if approval.status != "pending":
            raise ApprovalAlreadyDecidedError(f"approval is {approval.status}")
        if approval.forbid_owner_approval and view.agent_owner_id == actor.user_id:
            raise SelfApprovalError("you own this agent, so you can't decide this approval")
        if any(v.user_id == actor.user_id for v in view.votes):
            raise ApprovalAlreadyDecidedError("you have already voted on this approval")
        confirmation_ok = False
        if vote == "approve" and approval.flagged:
            confirmation_ok = (confirmation or "").strip().lower() == confirmation_phrase(
                approval.action_hash
            )
            if not confirmation_ok:
                raise ConfirmationMismatchError(
                    "type the first 8 characters of the action hash to approve a flagged action"
                )
        record = ApprovalDecision(
            id=new_id("apd"),
            approval_id=approval.id,
            user_id=actor.user_id,
            vote=vote,
            reason=reason,
            confirmation_ok=confirmation_ok,
            decided_at=now,
        )
        self.session.add(record)
        await self.session.flush()
        view.votes.append(record)

        if vote == "reject":
            await self._finish(approval, action, "rejected", "APPROVAL_REJECTED", reason,
                               "user", actor.user_id)  # fmt: skip
        elif view.approvals_received >= approval.required_approvals:
            problem = await self._binding_problem(approval, action)
            if problem is not None:
                await self._finish(approval, action, "rejected", "GOVERNANCE_ERROR", problem,
                                   "system", "approval-check")  # fmt: skip
            else:
                approval.status = "approved"
                approval.decided_at = now
                await self.session.flush()
                await self._actions().transition(action, "approved", None, "user", actor.user_id)
        await self.audit.record(
            tenant_id=approval.tenant_id,
            event_type="approval.decided",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="approval",
            subject_id=approval.id,
            data={
                "action_id": action.id,
                "vote": vote,
                "reason": reason,
                "confirmation_ok": confirmation_ok,
                "status": approval.status,
                "approvals_received": view.approvals_received,
                "required_approvals": approval.required_approvals,
            },
        )
        await self.events.emit(
            tenant_id=approval.tenant_id,
            event_type="approval.decided",
            agent_id=action.agent_id,
            occurred_at=now,
            data={
                "approval_id": approval.id,
                "action_id": action.id,
                "vote": vote,
                "decided_by": actor.user_id,
                "status": approval.status if approval.status != "expired" else "rejected",
            },
        )
        return view

    async def _binding_problem(self, approval: Approval, action: Action) -> str | None:
        """Why the approval no longer matches the action and agent, or None (9.3, 9.10)."""
        try:
            recomputed = action_hash(action.canonical_action)
        except Exception:  # an unreadable payload can't be verified: deny
            return "the stored action can't be hashed"
        if not (recomputed == action.action_hash == approval.action_hash):
            return "the stored action no longer matches the approved hash"
        status = await self.session.scalar(select(Agent.status).where(Agent.id == action.agent_id))
        if status != "active":
            return f"the agent is {status or 'missing'}"
        return None

    # ================================================================ using an approval

    async def consume(self, action: Action, *, now: datetime | None = None) -> Approval:
        """Check and use the approval for ``action`` (9.10). Raises unless it may execute.

        The caller holds the action row lock. On success the approval is ``consumed``; a
        second call fails. Expired approvals are expired here and the action rejected.
        """
        now = now or _now()
        approval = await self.session.scalar(
            select(Approval)
            .where(Approval.action_id == action.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if approval is None:
            raise ApprovalNotUsableError("the action has no approval", action_id=action.id)
        if approval.status == "approved" and approval.expires_at <= now:
            await self._expire(approval, action)
        if approval.status != "approved":
            raise ApprovalNotUsableError(f"approval is {approval.status}", action_id=action.id)
        problem = await self._binding_problem(approval, action)
        if problem is not None:
            await self.audit.record(
                tenant_id=approval.tenant_id,
                event_type="approval.use_refused",
                actor_type="system",
                actor_id="approval-check",
                subject_type="approval",
                subject_id=approval.id,
                data={"action_id": action.id, "problem": problem},
            )
            raise ApprovalNotUsableError(problem, action_id=action.id)
        result = await self.session.execute(
            update(Approval)
            .where(Approval.id == approval.id, Approval.status == "approved")
            .values(status="consumed", consumed_at=now)
            .execution_options(synchronize_session=False)
        )
        if getattr(result, "rowcount", 0) != 1:
            raise ApprovalNotUsableError("approval was already used", action_id=action.id)
        approval.status, approval.consumed_at = "consumed", now
        await self.audit.record(
            tenant_id=approval.tenant_id,
            event_type="approval.consumed",
            actor_type="system",
            actor_id="approval-check",
            subject_type="approval",
            subject_id=approval.id,
            data={"action_id": action.id, "action_hash": approval.action_hash},
        )
        return approval

    async def verify_usable(self, action: Action) -> Approval:
        """Like :meth:`consume` but without using it (to check before a real execution)."""
        approval = await self.for_action(action.id)
        if approval is None or approval.status != "approved" or approval.expires_at <= _now():
            raise ApprovalNotUsableError("the action has no usable approval", action_id=action.id)
        problem = await self._binding_problem(approval, action)
        if problem is not None:
            raise ApprovalNotUsableError(problem, action_id=action.id)
        return approval

    async def cancel_for_action(self, action: Action, reason: str) -> None:
        """The agent cancelled the action: its open approval is cancelled too."""
        approval = await self.session.scalar(
            select(Approval).where(Approval.action_id == action.id).with_for_update()
        )
        if approval is not None and approval.status in ("pending", "approved"):
            approval.status, approval.decided_at, approval.final_reason = (
                "cancelled", _now(), reason,
            )  # fmt: skip
            await self.session.flush()
            await self.audit.record(
                tenant_id=approval.tenant_id,
                event_type="approval.cancelled",
                actor_type="agent",
                actor_id=action.agent_id,
                subject_type="approval",
                subject_id=approval.id,
                data={"action_id": action.id, "reason": reason},
            )

    # ================================================================ sweeping (9.4)

    async def expire_due(self, tenant_id: str | None = None, *, limit: int = 500) -> int:
        """Expire overdue approvals; reject pending ones whose agent is no longer active."""
        now = _now()
        stmt = (
            select(Approval, Action)
            .join(Action, Action.id == Approval.action_id)
            .join(Agent, Agent.id == Action.agent_id)
            .where(
                ((Approval.status.in_(("pending", "approved"))) & (Approval.expires_at <= now))
                | ((Approval.status == "pending") & (Agent.status != "active"))
            )
            .order_by(Approval.expires_at)
            .limit(limit)
            .with_for_update(of=(Approval, Action), skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if tenant_id is not None:
            stmt = stmt.where(Approval.tenant_id == tenant_id)
        count = 0
        for approval, action in (await self.session.execute(stmt)).all():
            if approval.expires_at <= now:
                await self._expire(approval, action)
            else:
                await self._finish(
                    approval, action, "rejected", "AGENT_SUSPENDED", "the agent was suspended",
                    "system", "approval-sweeper",
                )  # fmt: skip
            count += 1
        return count

    async def _expire(self, approval: Approval, action: Action) -> None:
        approval.status, approval.decided_at = "expired", _now()
        approval.final_reason = "approval expired"
        await self.session.flush()
        if action.status in ("pending_approval", "approved"):
            await self._actions().transition(
                action, "rejected", "APPROVAL_EXPIRED", "system", "approval-sweeper"
            )
        await self.audit.record(
            tenant_id=approval.tenant_id,
            event_type="approval.expired",
            actor_type="system",
            actor_id="approval-sweeper",
            subject_type="approval",
            subject_id=approval.id,
            data={"action_id": action.id},
        )
        await self.events.emit(
            tenant_id=approval.tenant_id,
            event_type="approval.expired",
            data={"approval_id": approval.id, "action_id": action.id},
        )

    async def _finish(
        self,
        approval: Approval,
        action: Action,
        status: str,
        reason_code: str,
        reason: str,
        actor_type: ActorType,
        actor_id: str,
    ) -> None:
        approval.status, approval.decided_at, approval.final_reason = status, _now(), reason
        await self.session.flush()
        if action.status in ("pending_approval", "approved"):
            await self._actions().transition(action, "rejected", reason_code, actor_type, actor_id)

    def _actions(self) -> Any:
        from reinly_server.actions.service import ActionService  # circular at import time

        return ActionService(self.session)
