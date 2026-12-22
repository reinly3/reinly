"""Action intake and lifecycle (Phase 5): propose, status, result, cancel and admin views.

The proposal flow follows 02-request-lifecycle.md:

1. **Validate and normalise** (schema, size, target normalisation, hash). Malformed input is
   refused with 422/413 and never stored.
2. **Idempotency**: the same ``idempotency_key`` and the same action returns the existing
   action; the same key with a different action is ``409 IDEMPOTENCY_CONFLICT``.
3. **Log the proposal** (action row ``proposed`` + audit entry + live event) and **commit
   before evaluating** (US-LOG-01: nothing is evaluated that isn't recorded).
4. **Kill check**: a suspended agent's action is ``blocked`` (``AGENT_SUSPENDED``) and the
   agent gets ``403`` with the ``action_id``.
5. **Evaluate** with a time limit (the decision engine, Phase 8). Any error, timeout or
   missing engine ends ``blocked`` with ``GOVERNANCE_ERROR`` (fail closed). The decision is
   stored in ``decisions`` and written to the audit log.

Every status change goes through :meth:`ActionService._transition`, which checks the
lifecycle table, writes an audit entry and queues the live events.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.canonical import (
    MAX_ACTION_BYTES,
    ActionInvalidError,
    CanonicalAction,
    canonicalise,
)
from reinly_server.actions.evaluation import (
    Decision,
    EvaluationRequest,
    Evaluator,
    UnavailableEvaluator,
)
from reinly_server.actions.lifecycle import check_transition, is_final
from reinly_server.actions.models import Action, Execution
from reinly_server.actions.schemas import AgentReportedResult, ProposeActionRequest
from reinly_server.agents.models import Agent
from reinly_server.audit.models import AuditLog
from reinly_server.audit.service import ActorType, AuditService
from reinly_server.auth.service import AgentStoppedError
from reinly_server.core.errors import (
    ConflictError,
    ErrorCode,
    GovernanceUnavailableError,
    NotFoundError,
    ReinlyError,
    ValidationFailedError,
)
from reinly_server.core.ids import is_valid_id, new_id
from reinly_server.core.redaction import redact
from reinly_server.core.repository import MAX_PAGE_SIZE, Service
from reinly_server.decision.models import DecisionRecord
from reinly_server.events.service import EventService
from reinly_server.killswitch.service import KillSwitchActiveError
from reinly_server.tokens.client import GatewayRunner

logger = logging.getLogger("reinly.actions")

MAX_SUMMARY_STRING = 512  # parameter strings in audit entries are cut to this length
MAX_SUMMARY_ITEMS = 50


def _now() -> datetime:
    return datetime.now(UTC)


def summarise(value: Any, depth: int = 0) -> Any:
    """Redacted, size-limited copy of parameters for the audit log (06 §6, 5.2.6)."""
    value = redact(value) if depth == 0 else value
    if depth > 6:
        return "…"
    if isinstance(value, str):
        return value if len(value) <= MAX_SUMMARY_STRING else value[:MAX_SUMMARY_STRING] + "…"
    if isinstance(value, list):
        items = [summarise(v, depth + 1) for v in value[:MAX_SUMMARY_ITEMS]]
        return items + (["…"] if len(value) > MAX_SUMMARY_ITEMS else [])
    if isinstance(value, dict):
        keys = list(value)[:MAX_SUMMARY_ITEMS]
        return {k: summarise(value[k], depth + 1) for k in keys}
    return value


def encode_cursor(action_id: str) -> str:
    return base64.urlsafe_b64encode(action_id.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> str:
    try:
        value = base64.urlsafe_b64decode((cursor + "=" * (-len(cursor) % 4)).encode()).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValidationFailedError("invalid cursor") from exc
    if not is_valid_id(value, "act"):
        raise ValidationFailedError("invalid cursor")
    return value


class IdempotencyConflictError(ConflictError):
    code = ErrorCode.IDEMPOTENCY_CONFLICT


class NotExecutableError(ConflictError):
    code = ErrorCode.ACTION_NOT_EXECUTABLE


class ActionTooLargeError(ReinlyError):
    code = ErrorCode.ACTION_TOO_LARGE


class ActionService(Service):
    def __init__(
        self,
        session: AsyncSession,
        *,
        evaluator: Evaluator | None = None,
        evaluation_timeout_s: float = 2.0,
        gateway: GatewayRunner | None = None,
        redis: Redis | None = None,
    ) -> None:
        super().__init__(session)
        self.gateway = gateway
        self.redis = redis
        self.audit = AuditService(session)
        self.events = EventService(session)
        self.evaluator: Evaluator = evaluator or UnavailableEvaluator()
        self.evaluation_timeout_s = evaluation_timeout_s

    # ================================================================ propose

    async def propose(
        self, agent: Agent, request: ProposeActionRequest
    ) -> tuple[Action, Decision | None]:
        canonical = self._canonicalise(agent, request)
        context = canonical.context
        parent_action_id = context.get("parent_action_id")
        if (
            parent_action_id is not None
            and await self._get(agent.tenant_id, parent_action_id) is None
        ):
            raise ValidationFailedError(
                "parent action not found",
                errors=[{"pointer": "/action/context/parent_action_id", "message": "not found"}],
            )

        if request.idempotency_key is not None:
            existing = await self._by_idempotency_key(agent.id, request.idempotency_key)
            if existing is not None:
                return self._replay(existing, canonical), await self.decision_of(existing)

        try:
            action = await self._log_proposal(agent, request, canonical)
        except _Replay as replay:  # a concurrent request with the same key won the insert
            return replay.action, await self.decision_of(replay.action)

        # Kill check (the agent may have been suspended since its token was issued).
        status = await self.session.scalar(select(Agent.status).where(Agent.id == agent.id))
        if status != "active":
            await self._transition(action, "blocked", "AGENT_SUSPENDED", "system", "kill-check")
            await self.session.commit()
            raise AgentStoppedError(status or "suspended", action_id=action.id)
        if await self._global_stop(agent.tenant_id):  # 11.4, 11.6
            await self._transition(action, "blocked", "KILL_SWITCH_ACTIVE", "system", "kill-check")
            await self.session.commit()
            raise KillSwitchActiveError(action_id=action.id)

        await self._transition(action, "evaluating", None, "system", "evaluator")
        decision, evaluation_ms = await self._evaluate(agent, action, canonical)
        if decision is None:
            await self._transition(action, "blocked", "GOVERNANCE_ERROR", "system", "evaluator")
        else:
            decision = await self._record_decision(action, decision, evaluation_ms)
            # 02 §4.1: an allowed gateway action runs in the same round trip.
            if (
                decision.outcome == "allow"
                and action.enforcement_mode == "gateway"
                and decision.decision_id is not None
                and self.gateway is not None
                and not await self._global_stop(action.tenant_id)
            ):
                await self._run(action, decision.decision_id, None, None)
        return action, decision

    def _canonicalise(self, agent: Agent, request: ProposeActionRequest) -> CanonicalAction:
        try:
            return canonicalise(request.action, agent.tenant_id, agent.id)
        except ActionInvalidError as error:
            if str(error) == "action too large":
                raise ActionTooLargeError(
                    f"the action is larger than {MAX_ACTION_BYTES} bytes"
                ) from error
            raise ValidationFailedError(str(error), errors=error.errors) from error

    async def _by_idempotency_key(self, agent_id: str, key: str) -> Action | None:
        return await self.session.scalar(
            select(Action).where(Action.agent_id == agent_id, Action.idempotency_key == key)
        )

    @staticmethod
    def _replay(existing: Action, canonical: CanonicalAction) -> Action:
        if existing.action_hash != canonical.action_hash:
            raise IdempotencyConflictError(
                "this idempotency key was used for a different action", action_id=existing.id
            )
        return existing

    async def _log_proposal(
        self, agent: Agent, request: ProposeActionRequest, canonical: CanonicalAction
    ) -> Action:
        """Insert the action and its audit entry and event, then commit (T1)."""
        agent_id, tenant_id, agent_name = agent.id, agent.tenant_id, agent.name
        context = canonical.context
        now = _now()
        action = Action(
            id=new_id("act"),
            tenant_id=tenant_id,
            agent_id=agent_id,
            type=canonical.type,
            resource=canonical.resource,
            status="proposed",
            reason_code=None,
            enforcement_mode=request.enforcement,
            action_hash=canonical.action_hash,
            canonical_action=canonical.hashed_payload,
            context=context,
            session_id=context.get("session_id"),
            parent_action_id=context.get("parent_action_id"),
            delegation_chain=list(context.get("delegation_chain") or []),
            idempotency_key=request.idempotency_key,
            auto_execute_on_approval=request.auto_execute_on_approval,
            received_at=now,
            updated_at=now,
            completed_at=None,
        )
        self.session.add(action)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            # Lost a race on the same idempotency key: answer like a replay.
            await self.session.rollback()
            if request.idempotency_key is None:
                raise
            existing = await self._by_idempotency_key(agent_id, request.idempotency_key)
            if existing is None:
                raise
            raise _Replay(self._replay(existing, canonical)) from exc
        payload = canonical.hashed_payload
        await self.audit.record(
            tenant_id=agent.tenant_id,
            event_type="action.proposed",
            actor_type="agent",
            actor_id=agent.id,
            subject_type="action",
            subject_id=action.id,
            data={
                "type": action.type,
                "resource": action.resource,
                "action_hash": action.action_hash,
                "enforcement_mode": action.enforcement_mode,
                "target": payload["target"],
                "parameters": summarise(payload["parameters"]),
                "session_id": action.session_id,
                "parent_action_id": action.parent_action_id,
                "delegation_chain": action.delegation_chain,
                "idempotency_key": action.idempotency_key,
            },
        )
        await self.events.emit(
            tenant_id=agent.tenant_id,
            event_type="action.proposed",
            agent_id=agent.id,
            occurred_at=now,
            data={
                "action_id": action.id,
                "agent_id": agent.id,
                "agent_name": agent_name,
                "type": action.type,
                "resource": action.resource,
                "enforcement_mode": action.enforcement_mode,
                "session_id": action.session_id,
            },
        )
        await self.session.commit()
        return action

    async def _evaluate(
        self, agent: Agent, action: Action, canonical: CanonicalAction
    ) -> tuple[Decision | None, float]:
        """Ask the evaluator. ``None`` = no usable decision (fail closed)."""
        request = EvaluationRequest(
            tenant_id=agent.tenant_id,
            agent_id=agent.id,
            action_id=action.id,
            hashed_payload=canonical.hashed_payload,
            resource=canonical.resource,
            enforcement_mode=action.enforcement_mode,
            delegation_chain=tuple(action.delegation_chain),
        )
        started = time.perf_counter()
        try:
            decision = await asyncio.wait_for(
                self.evaluator.evaluate(request), timeout=self.evaluation_timeout_s
            )
            if not isinstance(decision, Decision):
                raise TypeError("evaluator returned no Decision")
        except Exception as exc:  # any failure, timeout or missing engine: deny
            logger.warning(
                "evaluation failed; action blocked",
                extra={"action_id": action.id, "error": type(exc).__name__},
            )
            await self.audit.record(
                tenant_id=action.tenant_id,
                event_type="action.evaluation_failed",
                actor_type="system",
                actor_id="evaluator",
                subject_type="action",
                subject_id=action.id,
                data={"error": type(exc).__name__, "message": str(exc)[:500]},
            )
            return None, (time.perf_counter() - started) * 1000
        return decision, (time.perf_counter() - started) * 1000

    async def _record_decision(
        self, action: Action, decision: Decision, evaluation_ms: float
    ) -> Decision:
        """Persist the decision (8.4) and move the action to its next state."""
        if decision.policy_set_version_id and decision.risk_config_version_id:
            record = DecisionRecord(
                id=new_id("dec"),
                tenant_id=action.tenant_id,
                action_id=action.id,
                outcome=decision.outcome,
                category=decision.category,
                risk_score=decision.risk_score,
                reason_code=decision.reason_code,
                risk_explanation=decision.risk_explanation,
                matched_rules=decision.matched_rules,
                policy_set_version_id=decision.policy_set_version_id,
                risk_config_version_id=decision.risk_config_version_id,
                evaluation_ms=round(evaluation_ms, 3),
                decided_at=_now(),
            )
            self.session.add(record)
            await self.session.flush()
            decision = replace(decision, decision_id=record.id)
        if decision.outcome == "deny":
            target, reason = "blocked", decision.reason_code or "POLICY_DENIED"
        elif decision.outcome == "allow":
            target, reason = "approved", None
        else:
            target, reason = "pending_approval", None
        await self.audit.record(
            tenant_id=action.tenant_id,
            event_type="action.decided",
            actor_type="system",
            actor_id="decision-engine",
            subject_type="action",
            subject_id=action.id,
            data={
                "outcome": decision.outcome,
                "category": decision.category,
                "risk_score": decision.risk_score,
                "reason_code": decision.reason_code,
                "message": decision.message,
                "matched_rules": decision.matched_rules,
                "risk_explanation": decision.risk_explanation,
                "evaluation_ms": round(evaluation_ms, 3),
                "decision_id": decision.decision_id,
                "policy_set_version_id": decision.policy_set_version_id,
                "risk_config_version_id": decision.risk_config_version_id,
                "approval": decision.approval,
                "outside_agent_roles": decision.outside_agent_roles,
            },
        )
        await self.events.emit(
            tenant_id=action.tenant_id,
            event_type="action.decided",
            agent_id=action.agent_id,
            data={
                "action_id": action.id,
                "agent_id": action.agent_id,
                "outcome": decision.outcome,
                "category": decision.category,
                "risk_score": decision.risk_score,
                "reason_code": decision.reason_code,
                "status": target,
                "top_rules": [str(r.get("rule_id")) for r in decision.matched_rules[:3]],
            },
        )
        await self._transition(action, target, reason, "system", "decision-engine")
        if target == "pending_approval" and decision.decision_id is not None:
            from reinly_server.approvals.service import create_approval

            await create_approval(self.session, action, decision)
        return decision

    # ================================================================ agent calls

    async def get_for_tenant(self, tenant_id: str, action_id: str, *, lock: bool = False) -> Action:
        action = await self._get(tenant_id, action_id, lock=lock)
        if action is None:
            raise NotFoundError(f"action {action_id} not found")
        return action

    async def get_for_agent(
        self, agent: Agent, action_id: str, *, lock: bool = False, fresh: bool = False
    ) -> Action:
        """The agent's own action (404 for anyone else's). ``fresh`` re-reads the row."""
        action = await self._get(agent.tenant_id, action_id, lock=lock, fresh=fresh)
        if action is None or action.agent_id != agent.id:
            raise NotFoundError(f"action {action_id} not found")
        return action

    async def report_result(
        self, agent: Agent, action_id: str, body: AgentReportedResult
    ) -> Action:
        """Record what an agent did with an approved advisory action (5.2.4)."""
        action = await self.get_for_agent(agent, action_id, lock=True)
        if action.enforcement_mode != "advisory":
            raise NotExecutableError(
                "results of gateway actions come from the gateway", action_id=action.id
            )
        if action.status != "approved":
            raise NotExecutableError(
                f"action is {action.status}, not approved", action_id=action.id
            )
        await self._use_approval_if_any(action)
        final, reason = {
            "succeeded": ("succeeded", None),
            "failed": ("failed", "EXECUTION_FAILED"),
            "timeout": ("failed", "EXECUTION_TIMEOUT"),
            "cancelled": ("cancelled", "CANCELLED_BY_AGENT"),
        }[body.status]
        duration_ms = int((body.finished_at - body.started_at).total_seconds() * 1000)
        result = summarise({"summary": body.summary, "error_message": body.error_message})
        self.session.add(
            Execution(
                id=new_id("exe"),
                tenant_id=action.tenant_id,
                action_id=action.id,
                token_jti=None,
                source="agent",
                status=body.status,
                started_at=body.started_at,
                finished_at=body.finished_at,
                exit_code=body.exit_code,
                http_status=body.http_status,
                rows_affected=body.rows_affected,
                result={k: v for k, v in result.items() if v is not None},
                error_code=reason,
            )
        )
        await self._transition(action, "executing", None, "agent", agent.id)
        await self.audit.record(
            tenant_id=action.tenant_id,
            event_type="action.executed",
            actor_type="agent",
            actor_id=agent.id,
            subject_type="action",
            subject_id=action.id,
            data={
                "source": "agent",
                "status": body.status,
                "duration_ms": duration_ms,
                "exit_code": body.exit_code,
                "http_status": body.http_status,
                "rows_affected": body.rows_affected,
                **{k: v for k, v in result.items() if v is not None},
            },
        )
        await self._transition(
            action, final, reason, "agent", agent.id, duration_ms=duration_ms, result_source="agent"
        )
        return action

    async def cancel(self, agent: Agent, action_id: str) -> Action:
        action = await self.get_for_agent(agent, action_id, lock=True)
        if is_final(action.status):
            return action
        if action.status not in ("pending_approval", "approved"):
            raise ConflictError(f"a {action.status} action can't be cancelled", action_id=action.id)
        await self._transition(action, "cancelled", "CANCELLED_BY_AGENT", "agent", agent.id)
        from reinly_server.approvals.service import ApprovalService

        await ApprovalService(self.session).cancel_for_action(action, "cancelled by the agent")
        return action

    async def _use_approval_if_any(self, action: Action) -> None:
        """An approved action that went through approval must use it, exactly once (9.10)."""
        from reinly_server.approvals.service import ApprovalNotUsableError, ApprovalService

        approvals = ApprovalService(self.session)
        if await approvals.for_action(action.id) is None:
            return  # auto-allowed (LOW): no approval to use
        try:
            await approvals.consume(action)
        except ApprovalNotUsableError:
            await self.session.commit()  # keep the refusal (and any expiry) on record
            raise

    async def execute(self, agent: Agent, action_id: str) -> Action:
        """Run an approved gateway action (02 §4.2). Checks everything, then the gateway."""
        action = await self.get_for_agent(agent, action_id, lock=True)
        if action.enforcement_mode != "gateway":
            raise NotExecutableError(
                "advisory actions are executed by the agent", action_id=action.id
            )
        if action.status in ("executing", "succeeded", "failed"):
            return action  # already running or done: report it (idempotent)
        if action.status != "approved":
            raise NotExecutableError(
                f"action is {action.status}, not approved", action_id=action.id
            )
        status = await self.session.scalar(select(Agent.status).where(Agent.id == agent.id))
        if status != "active":
            raise AgentStoppedError(status or "suspended", action_id=action.id)
        return await self.execute_approved(action)

    async def _global_stop(self, tenant_id: str) -> bool:
        """The tenant's global kill switch. If it can't be read, the caller's error denies."""
        from reinly_server.killswitch.service import KillSwitchService

        return await KillSwitchService(self.session, self.redis).global_engaged(tenant_id)

    async def execute_approved(self, action: Action) -> Action:
        """Use the approval (if any) and run on the gateway. The caller locked the action."""
        from reinly_server.approvals.service import ApprovalNotUsableError, ApprovalService

        if await self._global_stop(action.tenant_id):  # 11.5: checked again before running
            raise KillSwitchActiveError(action_id=action.id)

        approvals = ApprovalService(self.session)
        approval = await approvals.for_action(action.id)
        if self.gateway is None:
            # Nothing can execute without a gateway. Check, but keep the approval unused.
            if approval is not None:
                try:
                    await approvals.verify_usable(action)
                except ApprovalNotUsableError:
                    await approvals.expire_due(action.tenant_id)
                    await self.session.commit()
                    raise
            raise GovernanceUnavailableError("the execution gateway is not available")
        record = await self.session.scalar(
            select(DecisionRecord).where(DecisionRecord.action_id == action.id)
        )
        if record is None:
            raise NotExecutableError("the action has no stored decision", action_id=action.id)
        if approval is None:
            if record.outcome != "allow":
                raise NotExecutableError("the action needs an approval", action_id=action.id)
            return await self._run(action, record.id, None, None)
        try:
            used = await approvals.consume(action)
        except ApprovalNotUsableError:
            await self.session.commit()  # keep the refusal (and any expiry) on record
            raise
        return await self._run(action, record.id, used.id, bytes(used.nonce))

    async def _run(
        self, action: Action, decision_id: str, approval_id: str | None, nonce: bytes | None
    ) -> Action:
        from reinly_server.tokens.client import run_on_gateway

        assert self.gateway is not None  # noqa: S101 - checked by the callers
        return await run_on_gateway(
            self, action, decision_id=decision_id, approval_id=approval_id,
            approval_nonce=nonce, signer=self.gateway.signer, gateway_url=self.gateway.url,
            timeout_s=self.gateway.timeout_s, client=self.gateway.client,
            verify=self.gateway.verify,
        )  # fmt: skip

    # ================================================================ admin views

    async def list_actions(
        self,
        tenant_id: str,
        *,
        limit: int,
        cursor: str | None,
        agent_id: str | None = None,
        statuses: Sequence[str] = (),
        categories: Sequence[str] = (),
        types: Sequence[str] = (),
        session_id: str | None = None,
        received_from: datetime | None = None,
        received_to: datetime | None = None,
        query: str | None = None,
    ) -> tuple[list[tuple[Action, str, DecisionRecord | None]], str | None]:
        """Newest first: ``(action, agent name, decision)`` triples and the next cursor."""
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        stmt = (
            select(Action, Agent.name, DecisionRecord)
            .join(Agent, Agent.id == Action.agent_id)
            .outerjoin(DecisionRecord, DecisionRecord.action_id == Action.id)
            .where(Action.tenant_id == tenant_id)
            .order_by(Action.id.desc())
            .limit(limit + 1)
        )
        if cursor:
            stmt = stmt.where(Action.id < decode_cursor(cursor))
        if agent_id:
            stmt = stmt.where(Action.agent_id == agent_id)
        if statuses:
            stmt = stmt.where(Action.status.in_(list(statuses)))
        if types:
            stmt = stmt.where(Action.type.in_(list(types)))
        if categories:
            stmt = stmt.where(DecisionRecord.category.in_(list(categories)))
        if session_id:
            stmt = stmt.where(Action.session_id == session_id)
        if received_from:
            stmt = stmt.where(Action.received_at >= received_from)
        if received_to:
            stmt = stmt.where(Action.received_at < received_to)
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            stmt = stmt.where(Action.resource.ilike(f"%{escaped}%", escape="\\"))
        rows: list[tuple[Action, str, DecisionRecord | None]] = [
            (a, str(name), d) for a, name, d in (await self.session.execute(stmt)).all()
        ]
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1][0].id) if len(rows) > limit and page else None
        return page, next_cursor

    async def get_detail(self, tenant_id: str, action_id: str) -> tuple[Action, str]:
        row = (
            await self.session.execute(
                select(Action, Agent.name)
                .join(Agent, Agent.id == Action.agent_id)
                .where(Action.id == action_id, Action.tenant_id == tenant_id)
            )
        ).first()
        if row is None:
            raise NotFoundError(f"action {action_id} not found")
        return row[0], str(row[1])

    async def timeline(self, action: Action) -> Sequence[AuditLog]:
        result = await self.session.scalars(
            select(AuditLog)
            .where(
                and_(
                    AuditLog.subject_type == "action",
                    AuditLog.subject_id == action.id,
                    AuditLog.tenant_id == action.tenant_id,
                )
            )
            .order_by(AuditLog.id)
        )
        return result.all()

    async def decision_of(self, action: Action) -> Decision | None:
        """The decision recorded for this action: the decisions row, else its audit entry."""
        entry = await self.session.scalar(
            select(AuditLog)
            .where(
                AuditLog.subject_type == "action",
                AuditLog.subject_id == action.id,
                AuditLog.event_type == "action.decided",
            )
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
        record = await self.session.scalar(
            select(DecisionRecord).where(DecisionRecord.action_id == action.id)
        )
        if entry is None and record is None:
            return None
        data = entry.data if entry is not None else {}
        if record is not None:
            return Decision(
                outcome=record.outcome,  # type: ignore[arg-type]
                category=record.category,  # type: ignore[arg-type]
                risk_score=record.risk_score,
                reason_code=record.reason_code,
                message=data.get("message"),
                matched_rules=list(record.matched_rules),
                risk_explanation=dict(record.risk_explanation),
                policy_set_version_id=record.policy_set_version_id,
                risk_config_version_id=record.risk_config_version_id,
                approval=data.get("approval"),
                outside_agent_roles=bool(data.get("outside_agent_roles", False)),
                decision_id=record.id,
            )
        return Decision(
            outcome=data["outcome"],
            category=data["category"],
            risk_score=int(data["risk_score"]),
            reason_code=data.get("reason_code"),
            message=data.get("message"),
            matched_rules=list(data.get("matched_rules") or []),
            risk_explanation=dict(data.get("risk_explanation") or {}),
            approval=data.get("approval"),
            outside_agent_roles=bool(data.get("outside_agent_roles", False)),
        )

    async def execution_of(self, action: Action) -> Execution | None:
        return await self.session.scalar(select(Execution).where(Execution.action_id == action.id))

    # ================================================================ helpers

    async def _get(
        self, tenant_id: str, action_id: str, *, lock: bool = False, fresh: bool = False
    ) -> Action | None:
        stmt = select(Action).where(Action.id == action_id, Action.tenant_id == tenant_id)
        if lock:
            stmt = stmt.with_for_update()
        if lock or fresh:
            stmt = stmt.execution_options(populate_existing=True)
        return await self.session.scalar(stmt)

    async def transition(
        self,
        action: Action,
        target: str,
        reason_code: str | None,
        actor_type: ActorType,
        actor_id: str,
        *,
        duration_ms: int | None = None,
        result_source: Literal["gateway", "agent"] | None = None,
    ) -> None:
        """Public entry for other modules (approvals, gateway): same checks and records."""
        await self._transition(
            action, target, reason_code, actor_type, actor_id,
            duration_ms=duration_ms, result_source=result_source,
        )  # fmt: skip

    async def _transition(
        self,
        action: Action,
        target: str,
        reason_code: str | None,
        actor_type: ActorType,
        actor_id: str,
        *,
        duration_ms: int | None = None,
        result_source: Literal["gateway", "agent"] | None = None,
    ) -> None:
        check_transition(action.status, target)
        previous = action.status
        now = _now()
        action.status = target
        if reason_code is not None or is_final(target):
            action.reason_code = reason_code
        if is_final(target):
            action.completed_at = now
        await self.session.flush()
        await self.audit.record(
            tenant_id=action.tenant_id,
            event_type="action.status_changed",
            actor_type=actor_type,
            actor_id=actor_id,
            subject_type="action",
            subject_id=action.id,
            data={"from": previous, "to": target, "reason_code": reason_code},
        )
        await self.events.emit(
            tenant_id=action.tenant_id,
            event_type="action.status_changed",
            agent_id=action.agent_id,
            occurred_at=now,
            data={
                "action_id": action.id,
                "agent_id": action.agent_id,
                "from": previous,
                "to": target,
                "reason_code": reason_code,
            },
        )
        if is_final(target):
            await self.events.emit(
                tenant_id=action.tenant_id,
                event_type="action.completed",
                agent_id=action.agent_id,
                occurred_at=now,
                data={
                    "action_id": action.id,
                    "agent_id": action.agent_id,
                    "status": target,
                    "reason_code": reason_code,
                    "duration_ms": duration_ms,
                    "result_source": result_source,
                },
            )


class _Replay(Exception):  # noqa: N818 - control flow, not an error
    """Raised inside :meth:`ActionService._log_proposal` when a concurrent insert won."""

    def __init__(self, action: Action) -> None:
        super().__init__(action.id)
        self.action = action
