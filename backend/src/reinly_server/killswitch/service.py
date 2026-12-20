"""Kill switch (11.1-11.10; US-KILL-01..03, 02-request-lifecycle.md §4.5).

State:

* **Per agent:** ``agents.status`` (authoritative, re-read on every request) plus a history
  row in ``kill_switch_state`` for each suspend and resume.
* **Global (per tenant):** the latest ``kill_switch_state`` row with ``agent_id IS NULL``.
  Redis key ``kill:global:{tenant}`` is a cache in front of it (11.1). On a cache miss or
  any Redis error the database decides, and if the database can't answer the caller
  denies (04-failure-modes.md). Engaging writes the cache *before* committing, so the stop
  is visible at once (and again after it); releasing clears it only after the commit.
  Readers that fill a cache miss use ``SET NX``, so a read racing a stop can't overwrite it.

Stopping (an agent, or everything) also:

* rejects pending approvals and cancels approved-but-unexecuted actions (11.7);
* revokes unexpired execution tokens, which the gateway checks (11.7);
* asks the gateway to cancel in-flight executions (11.8), after the commit;
* pushes ``killswitch.changed`` / ``agent.status_changed`` to the agents' control streams
  and the tenant feed (11.9).

Every change is audited with who, when and why (11.10).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.audit.service import AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.errors import ConflictError, ErrorCode, ReinlyError
from reinly_server.core.repository import Service
from reinly_server.events.service import EventService
from reinly_server.killswitch.models import KillSwitchState
from reinly_server.tokens.models import ExecutionToken

logger = logging.getLogger("reinly.killswitch")
CONFIRMATION = "STOP ALL AGENTS"
CACHE_TTL_S = 30
REDIS_TIMEOUT_S = 0.05


class KillSwitchActiveError(ReinlyError):
    code = ErrorCode.KILL_SWITCH_ACTIVE

    def __init__(self, *, action_id: str | None = None) -> None:
        super().__init__("All agents are stopped by the global kill switch.", action_id=action_id)


@dataclass(frozen=True)
class GlobalState:
    engaged: bool
    reason: str | None = None
    changed_by: str | None = None
    changed_at: datetime | None = None


def cache_key(tenant_id: str) -> str:
    return f"kill:global:{tenant_id}"


def _now() -> datetime:
    return datetime.now(UTC)


class KillSwitchService(Service):
    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        super().__init__(session)
        self.redis = redis
        self.audit = AuditService(session)
        self.events = EventService(session)

    # ================================================================ reading (11.4)

    async def global_state(self, tenant_id: str) -> GlobalState:
        row = await self.session.scalar(
            select(KillSwitchState)
            .where(KillSwitchState.tenant_id == tenant_id, KillSwitchState.agent_id.is_(None))
            .order_by(KillSwitchState.changed_at.desc(), KillSwitchState.id.desc())
            .limit(1)
        )
        if row is None:
            return GlobalState(False)
        return GlobalState(row.engaged, row.reason, row.changed_by, row.changed_at)

    async def global_engaged(self, tenant_id: str) -> bool:
        """Fast path through Redis; the database decides on a miss or any Redis problem."""
        if self.redis is not None:
            try:
                cached = await self.redis.get(cache_key(tenant_id))
            except Exception:  # Redis down or slow: fall back to the database
                cached = None
            if cached is not None:
                return cached in (b"1", "1")
        engaged = (await self.global_state(tenant_id)).engaged
        await self._cache(tenant_id, engaged, only_if_missing=True)
        return engaged

    async def check(self, tenant_id: str, *, action_id: str | None = None) -> None:
        """Raise :class:`KillSwitchActiveError` if the tenant's global stop is engaged."""
        if await self.global_engaged(tenant_id):
            raise KillSwitchActiveError(action_id=action_id)

    async def suspended_agents(self, tenant_id: str) -> list[dict[str, Any]]:
        agents = await self.session.scalars(
            select(Agent)
            .where(Agent.tenant_id == tenant_id, Agent.status == "suspended")
            .order_by(Agent.status_changed_at.desc(), Agent.id)
        )
        out = []
        for agent in agents:
            reason = agent.status_reason or ""
            cascade = None
            if reason.startswith("cascade from agt_"):
                cascade = reason.split(":", 1)[0].removeprefix("cascade from ")
            out.append(
                {
                    "agent_id": agent.id,
                    "name": agent.name,
                    "reason": reason,
                    "since": agent.status_changed_at or agent.updated_at,
                    "cascade_from": cascade,
                }
            )
        return out

    # ================================================================ global stop (11.3, 11.10)

    async def engage_global(self, actor: AdminPrincipal, reason: str) -> list[str]:
        """Stop every agent of the tenant. Returns agent ids whose work must be cancelled."""
        current = await self.global_state(actor.tenant_id)
        if current.engaged:
            raise ConflictError("the global kill switch is already engaged")
        await self._cache(actor.tenant_id, True)  # visible before the commit: deny early
        await self._record(actor, None, True, reason)
        agent_ids = await self._active_agent_ids(actor.tenant_id)
        await self.invalidate(actor.tenant_id, None, "KILL_SWITCH_ACTIVE", actor.user_id)
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="killswitch.engaged",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="tenant",
            subject_id=actor.tenant_id,
            data={"scope": "global", "reason": reason, "agents": len(agent_ids)},
        )
        await self._push(actor, None, True, reason, agent_ids)
        return agent_ids

    async def release_global(self, actor: AdminPrincipal, reason: str) -> None:
        current = await self.global_state(actor.tenant_id)
        if not current.engaged:
            raise ConflictError("the global kill switch is not engaged")
        await self._record(actor, None, False, reason)
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="killswitch.released",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="tenant",
            subject_id=actor.tenant_id,
            data={"scope": "global", "reason": reason},
        )
        await self._push(actor, None, False, reason, await self._active_agent_ids(actor.tenant_id))

    async def after_engage_commit(self, tenant_id: str) -> None:
        await self._cache(tenant_id, True)

    async def after_release_commit(self, tenant_id: str) -> None:
        await self._cache(tenant_id, False)

    # ================================================================ one agent (11.2)

    async def after_suspend(self, actor: AdminPrincipal, agent_ids: list[str], reason: str) -> None:
        """History rows, invalidation and push for agents just suspended (with descendants)."""
        for agent_id in agent_ids:
            await self._record(actor, agent_id, True, reason)
        await self.invalidate(actor.tenant_id, agent_ids, "AGENT_SUSPENDED", actor.user_id)
        for agent_id in agent_ids:
            await self.events.emit(
                tenant_id=actor.tenant_id,
                event_type="killswitch.changed",
                agent_id=agent_id,
                data={"scope": "agent", "agent_id": agent_id, "engaged": True,
                      "reason": reason, "changed_by": actor.user_id},
            )  # fmt: skip

    async def after_resume(self, actor: AdminPrincipal, agent_id: str, reason: str) -> None:
        await self._record(actor, agent_id, False, reason)
        await self.events.emit(
            tenant_id=actor.tenant_id,
            event_type="killswitch.changed",
            agent_id=agent_id,
            data={"scope": "agent", "agent_id": agent_id, "engaged": False,
                  "reason": reason, "changed_by": actor.user_id},
        )  # fmt: skip

    # ================================================================ invalidation (11.7)

    async def invalidate(
        self, tenant_id: str, agent_ids: list[str] | None, reason_code: str, user_id: str
    ) -> dict[str, int]:
        """Reject pending approvals, cancel approved work, revoke unexpired tokens."""
        from reinly_server.actions.service import ActionService

        actions = ActionService(self.session)
        now = _now()
        stmt = (
            select(Action)
            .where(
                Action.tenant_id == tenant_id,
                Action.status.in_(("pending_approval", "approved")),
            )
            .order_by(Action.id)
            .with_for_update()
        )
        if agent_ids is not None:
            stmt = stmt.where(Action.agent_id.in_(agent_ids))
        counts = {"rejected": 0, "cancelled": 0, "tokens_revoked": 0}
        for action in (await self.session.scalars(stmt)).all():
            approval = await self.session.scalar(
                select(Approval).where(Approval.action_id == action.id).with_for_update()
            )
            if action.status == "pending_approval":
                if approval is not None and approval.status == "pending":
                    approval.status, approval.decided_at = "rejected", now
                    approval.final_reason = f"stopped by the kill switch ({reason_code})"
                await actions.transition(action, "rejected", reason_code, "user", user_id)
                counts["rejected"] += 1
            else:
                if approval is not None and approval.status == "approved":
                    approval.status, approval.decided_at = "cancelled", now
                    approval.final_reason = f"stopped by the kill switch ({reason_code})"
                await actions.transition(
                    action, "cancelled", "CANCELLED_BY_KILL_SWITCH", "user", user_id
                )
                counts["cancelled"] += 1
        token_stmt = (
            update(ExecutionToken)
            .where(
                ExecutionToken.tenant_id == tenant_id,
                ExecutionToken.revoked_at.is_(None),
                ExecutionToken.expires_at > now,
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        if agent_ids is not None:
            token_stmt = token_stmt.where(
                ExecutionToken.action_id.in_(
                    select(Action.id).where(Action.agent_id.in_(agent_ids))
                )
            )
        result = await self.session.execute(token_stmt)
        counts["tokens_revoked"] = int(getattr(result, "rowcount", 0) or 0)
        await self.session.flush()
        return counts

    # ================================================================ helpers

    async def _record(
        self, actor: AdminPrincipal, agent_id: str | None, engaged: bool, reason: str
    ) -> None:
        self.session.add(
            KillSwitchState(
                tenant_id=actor.tenant_id, agent_id=agent_id, engaged=engaged, reason=reason,
                changed_by=actor.user_id, changed_at=_now(),
            )
        )  # fmt: skip
        await self.session.flush()

    async def _active_agent_ids(self, tenant_id: str) -> list[str]:
        rows = await self.session.scalars(
            select(Agent.id).where(Agent.tenant_id == tenant_id, Agent.status == "active")
        )
        return list(rows)

    async def _push(
        self,
        actor: AdminPrincipal,
        agent_id: str | None,
        engaged: bool,
        reason: str,
        agent_ids: list[str],
    ) -> None:
        data = {"scope": "global", "agent_id": agent_id, "engaged": engaged, "reason": reason,
                "changed_by": actor.user_id}  # fmt: skip
        await self.events.emit(
            tenant_id=actor.tenant_id, event_type="killswitch.changed", data=data
        )
        for target in agent_ids:  # each agent's control stream (the tenant feed has it once)
            await self.events.emit_control_only(
                tenant_id=actor.tenant_id, event_type="killswitch.changed", agent_id=target,
                data=data,
            )  # fmt: skip

    async def _cache(self, tenant_id: str, engaged: bool, *, only_if_missing: bool = False) -> None:
        """Writers overwrite; readers filling a miss use NX, so they can't undo a stop."""
        if self.redis is None:
            return
        try:
            await self.redis.set(
                cache_key(tenant_id), "1" if engaged else "0", ex=CACHE_TTL_S,
                nx=only_if_missing,
            )  # fmt: skip
        except Exception:  # the database stays authoritative
            logger.warning("kill switch cache write failed", extra={"tenant_id": tenant_id})
