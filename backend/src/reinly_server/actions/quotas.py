"""Quotas on action proposals, per agent and per tenant (task 18.14).

The per-client rate limit (``core/rate_limit.py``) caps requests per credential. These
quotas cap what governance itself has to absorb, checked before a proposal is logged:

* ``agent_actions_per_minute``: one agent can't flood the decision engine.
* ``tenant_actions_per_minute``: one tenant's agents together can't starve the others.
* ``agent_max_pending_approvals``: one agent can't bury approvers in requests (approval
  fatigue, threat T-09). A new proposal is refused while that many of the agent's actions
  wait for a human.

Over a quota the answer is ``429 RATE_LIMITED`` with ``Retry-After``; the SDKs retry with
backoff and the call is not made in the meantime. If Redis can't be reached the proposal
is refused (fail closed), unless ``rate_limit_on_redis_error = "allow"`` (local only). The
per-minute quotas apply only while ``rate_limit_enabled`` is on, like the per-client limit;
the pending-approval cap is counted in PostgreSQL and always applies.
"""

from __future__ import annotations

import logging

from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.core.config import Settings
from reinly_server.core.errors import ErrorCode, GovernanceUnavailableError, ReinlyError
from reinly_server.core.rate_limit import RateLimiter

logger = logging.getLogger("reinly.quotas")
PENDING_RETRY_AFTER_S = 30


class QuotaExceededError(ReinlyError):
    code = ErrorCode.RATE_LIMITED


async def check_quotas(
    settings: Settings, redis: object | None, session: AsyncSession, agent: Agent
) -> None:
    """Raise if this agent or its tenant is over a quota; return quietly otherwise."""
    windows = [
        ("agent", agent.id, settings.agent_actions_per_minute),
        ("tenant", agent.tenant_id, settings.tenant_actions_per_minute),
    ]
    # The per-minute quotas are rate limiting and follow its switch: with rate_limit_enabled
    # off, Redis is optional and proposals carry on from PostgreSQL alone (04-failure-modes).
    if settings.rate_limit_enabled and any(limit for _, _, limit in windows):
        if redis is None:
            if settings.rate_limit_on_redis_error != "allow":
                raise GovernanceUnavailableError("quota store not configured")
        else:
            for scope, key, limit in windows:
                if not limit:
                    continue
                try:
                    result = await RateLimiter(redis, limit, prefix=f"quota:{scope}").hit(key)  # type: ignore[arg-type]
                except (RedisError, OSError) as error:
                    logger.warning("quota store unreachable", extra={"error": type(error).__name__})
                    if settings.rate_limit_on_redis_error == "allow":
                        break
                    raise GovernanceUnavailableError("quota store unreachable") from error
                if not result.allowed:
                    raise QuotaExceededError(
                        f"this {scope} has proposed more than {limit} actions this minute",
                        headers={"Retry-After": str(result.retry_after_s)},
                    )
    cap = settings.agent_max_pending_approvals
    if cap:
        pending = await session.scalar(
            select(func.count())
            .select_from(Action)
            .where(Action.agent_id == agent.id, Action.status == "pending_approval")
        )
        if (pending or 0) >= cap:
            raise QuotaExceededError(
                f"{pending} of this agent's actions are waiting for approval (limit {cap})",
                headers={"Retry-After": str(PENDING_RETRY_AFTER_S)},
            )
