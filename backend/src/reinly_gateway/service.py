"""The gateway's execution pipeline (10.1.2, 10.1.3, 10.1.5-10.1.8; ADR-0005).

Independently of the control plane, before anything runs:

1. Verify the token: Ed25519 signature with a known ``kid``, ``alg: EdDSA`` only, issuer,
   audience, expiry, all claims present.
2. The token is for the action named in the request.
3. **Consume the ``jti``** (unique insert into ``gateway.consumed_tokens``, plus a Redis
   ``SET NX`` when Redis is configured). A replay fails.
4. The control plane issued it: a matching, unrevoked ``reinly.execution_tokens`` row.
5. Load the **stored** action: tenant and agent match the token, status ``executing``, and
   the recomputed hash equals both the stored hash and the token's ``ah``.
6. The decision exists for this action and allows execution: ``allow``, or an approval
   outcome whose approval (``apr``) is for this action, has the token's nonce (``apn``),
   the same hash, and has been ``consumed`` by the control plane.
7. The agent is still active and the tenant's global kill switch is not engaged (11.5).
8. The executor re-validates the target against the gateway's own configuration.

Any failure refuses with ``GATEWAY_REJECTED`` and a reason, and is logged as a security
event. Executions are journalled before and after running.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_gateway.config import GatewaySettings
from reinly_gateway.executors.base import ExecutionContext, Executor, Outcome, Refused, Unavailable
from reinly_gateway.executors.database import DatabaseExecutor
from reinly_gateway.executors.file import FileExecutor
from reinly_gateway.executors.git import GitExecutor
from reinly_gateway.executors.http import HttpExecutor
from reinly_gateway.executors.terminal import TerminalExecutor
from reinly_gateway.models import ConsumedToken, ExecutionJournal
from reinly_gateway.vault import Vault
from reinly_server.actions.canonical import action_hash
from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.decision.models import DecisionRecord
from reinly_server.killswitch.models import KillSwitchState
from reinly_server.tokens.execution import TokenRejected, verify_execution_token
from reinly_server.tokens.models import ExecutionToken

security_log = logging.getLogger("reinly.gateway.security")
APPROVAL_OUTCOMES = frozenset({"require_approval", "require_flagged_approval"})


class GatewayRejected(Exception):  # noqa: N818
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ExecutorMissing(Exception):  # noqa: N818
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def default_executors() -> list[Executor]:
    return [FileExecutor(), TerminalExecutor(), DatabaseExecutor(), HttpExecutor(), GitExecutor()]


@dataclass
class Gateway:
    settings: GatewaySettings
    session_factory: async_sessionmaker[AsyncSession]
    keys: dict[str, Ed25519PublicKey]
    redis: Redis | None = None
    executors: Sequence[Executor] = ()

    def __post_init__(self) -> None:
        if not self.executors:
            self.executors = default_executors()
        self._by_type = {t: e for e in self.executors for t in e.types}
        # action id -> (task, tenant id, agent id): what the kill switch can cancel (11.8)
        self._running: dict[str, tuple[asyncio.Task[Outcome], str, str]] = {}

    def cancel(self, tenant_id: str, agent_ids: list[str] | None) -> int:
        """Cancel running executions of a tenant (or of some of its agents)."""
        count = 0
        for task, tenant, agent in list(self._running.values()):
            mine = tenant == tenant_id and (agent_ids is None or agent in agent_ids)
            if mine and not task.done():
                task.cancel()
                count += 1
        if count:
            security_log.warning(
                "executions cancelled by the kill switch",
                extra={"tenant_id": tenant_id, "count": count},
            )
        return count

    async def execute(self, action_id: str, token: str) -> Outcome:
        try:
            return await self._execute(action_id, token)
        except GatewayRejected as error:
            security_log.warning(
                "execution refused", extra={"action_id": action_id, "reason": error.reason}
            )
            raise

    async def _execute(self, action_id: str, token: str) -> Outcome:
        try:
            claims = verify_execution_token(token, self.keys)
        except TokenRejected as error:
            raise GatewayRejected(error.reason) from error
        if claims.action_id != action_id:
            raise GatewayRejected("the token is for a different action")

        async with self.session_factory() as session:
            await self._consume(session, claims.jti, action_id)
            await session.commit()  # spent now, even if a later check refuses it
            context = await self._verify(session, claims)
            executor = self._by_type.get(context.type)
            if executor is None:
                raise ExecutorMissing(f"no executor for {context.type}")
            journal = ExecutionJournal(
                action_id=action_id, jti=claims.jti, started_at=datetime.now(UTC)
            )
            session.add(journal)
            await session.commit()  # the token is spent and the start is journalled
            task = asyncio.ensure_future(executor.execute(context))
            self._running[action_id] = (task, context.tenant_id, context.agent_id)
            try:
                outcome = await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise  # the gateway itself is shutting down this request
                stopped = datetime.now(UTC)
                outcome = Outcome("cancelled", journal.started_at, stopped,
                                  {"error": "cancelled by the kill switch"},
                                  error_code="CANCELLED_BY_KILL_SWITCH")  # fmt: skip
            except Refused as error:
                journal.finished_at = datetime.now(UTC)
                journal.outcome = {"refused": str(error)}
                await session.commit()
                raise GatewayRejected(str(error)) from error
            except Unavailable as error:
                journal.finished_at = datetime.now(UTC)
                journal.outcome = {"unavailable": str(error)}
                await session.commit()
                raise ExecutorMissing(str(error)) from error
            finally:
                self._running.pop(action_id, None)
            outcome = outcome.scrubbed(context.secrets)
            journal.finished_at = outcome.finished_at
            journal.outcome = {k: v for k, v in outcome.as_dict().items() if k != "result"}
            await session.commit()
            return outcome

    async def _consume(self, session: AsyncSession, jti: str, action_id: str) -> None:
        if self.redis is not None:
            try:
                fresh = await self.redis.set(f"gateway:jti:{jti}", action_id, nx=True, ex=3600)
            except Exception as error:  # Redis down: the DB check below still decides
                security_log.warning(
                    "redis jti check failed", extra={"error": type(error).__name__}
                )
                fresh = True
            if not fresh:
                raise GatewayRejected("token already used")
        session.add(ConsumedToken(jti=jti, action_id=action_id, consumed_at=datetime.now(UTC)))
        try:
            await session.flush()
        except IntegrityError as error:
            await session.rollback()
            raise GatewayRejected("token already used") from error

    async def _verify(self, session: AsyncSession, claims: Any) -> ExecutionContext:
        issued = await session.get(ExecutionToken, claims.jti)
        if issued is None or issued.revoked_at is not None:
            raise GatewayRejected("the token was not issued or was revoked")
        if (issued.action_id, issued.decision_id, issued.tenant_id) != (
            claims.action_id, claims.decision_id, claims.tenant_id,
        ):  # fmt: skip
            raise GatewayRejected("the token does not match its issue record")
        if (issued.approval_id or None) != claims.approval_id:
            raise GatewayRejected("the token's approval does not match its issue record")

        action = await session.get(Action, claims.action_id)
        if action is None:
            raise GatewayRejected("action not found")
        if action.tenant_id != claims.tenant_id or action.agent_id != claims.agent_id:
            raise GatewayRejected("the token is for another tenant or agent")
        if action.status != "executing":
            raise GatewayRejected(f"action is {action.status}, not executing")
        try:
            recomputed = action_hash(action.canonical_action)
        except Exception as error:
            raise GatewayRejected("the stored action can't be hashed") from error
        if not (
            hmac.compare_digest(recomputed, action.action_hash)
            and hmac.compare_digest(recomputed, claims.action_hash)
        ):
            raise GatewayRejected("the stored action does not match the token's hash")

        decision = await session.get(DecisionRecord, claims.decision_id)
        if decision is None or decision.action_id != action.id:
            raise GatewayRejected("decision not found for this action")
        if decision.outcome == "allow":
            if claims.approval_id is not None:
                raise GatewayRejected("unexpected approval on an allowed action")
        elif decision.outcome in APPROVAL_OUTCOMES:
            approval = (
                await session.get(Approval, claims.approval_id) if claims.approval_id else None
            )
            if approval is None or approval.action_id != action.id:
                raise GatewayRejected("approval missing or for another action")
            if claims.approval_nonce is None or not hmac.compare_digest(
                approval.nonce, claims.approval_nonce
            ):
                raise GatewayRejected("approval nonce does not match")
            if approval.status != "consumed" or approval.action_hash != recomputed:
                raise GatewayRejected("approval is not consumed for this exact action")
        else:
            raise GatewayRejected(f"decision {decision.outcome} does not allow execution")

        agent_status = await session.scalar(select(Agent.status).where(Agent.id == action.agent_id))
        if agent_status != "active":
            raise GatewayRejected(f"agent is {agent_status or 'missing'}")
        stop = await session.scalar(
            select(KillSwitchState.engaged)
            .where(
                KillSwitchState.tenant_id == action.tenant_id, KillSwitchState.agent_id.is_(None)
            )
            .order_by(KillSwitchState.changed_at.desc(), KillSwitchState.id.desc())
            .limit(1)
        )
        if stop:
            raise GatewayRejected("the global kill switch is engaged")

        payload = action.canonical_action
        kek = self.settings.kek.get_secret_value() if self.settings.kek else None
        return ExecutionContext(
            tenant_id=action.tenant_id,
            agent_id=action.agent_id,
            action_id=action.id,
            type=str(payload["type"]),
            target=dict(payload["target"]),
            parameters=dict(payload["parameters"]),
            settings=self.settings,
            session=session,
            vault=Vault(session, kek, self.settings.kek_id),
        )
