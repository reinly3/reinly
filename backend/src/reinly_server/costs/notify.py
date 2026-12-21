"""Background work for budgets (15.7, 15.14).

* **Budget sweep:** usage recorded by the gateway (15.5) doesn't go through ``POST /v1/usage``,
  so every ``budget_check_interval_ms`` the agents with a budget and fresh usage are checked.
* **Budget alert webhook:** each new alert is sent once to the notification webhook (the same
  ``REINLY_APPROVAL_WEBHOOK_URL`` channel, ``X-Reinly-Event: budget.alert``), signed like the
  approval webhook. Email goes through that webhook (e.g. a mail relay) until SMTP lands.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.agents.models import Agent
from reinly_server.approvals.notify import TIMEOUT_S, sign
from reinly_server.core.config import Settings
from reinly_server.core.container import Container
from reinly_server.costs.models import BudgetAlert
from reinly_server.costs.service import CostService
from reinly_server.tokens.client import cancel_in_flight

logger = logging.getLogger("reinly.costs")
LOOKBACK = timedelta(minutes=10)
BATCH = 100


async def sweep_budgets(container: Container) -> int:
    """Check budgets of agents with recent usage. Returns how many agents were suspended."""
    factory = container.session_factory
    if factory is None:
        return 0
    suspended: list[tuple[str, list[str]]] = []
    async with factory() as session:
        service = CostService(session, container.redis, container.security.api_keys)
        since = datetime.now(UTC) - LOOKBACK
        for agent_id in await service.budgets_with_recent_usage(since):
            check = await service.check_budget(agent_id)
            if check.suspended:
                agent = await session.get(Agent, agent_id)
                if agent is not None:
                    suspended.append((agent.tenant_id, check.suspended))
        await session.commit()
    runner = container.gateway_runner()
    if runner is not None:
        for tenant_id, ids in suspended:
            await cancel_in_flight(runner, tenant_id, ids)
    return sum(len(ids) for _, ids in suspended)


def alert_payload(alert: BudgetAlert, agent_name: str, dashboard_url: str | None) -> dict[str, Any]:
    link = f"{dashboard_url.rstrip('/')}/agents/{alert.agent_id}" if dashboard_url else None
    return {
        "type": "budget.alert",
        "agent_id": alert.agent_id,
        "agent_name": agent_name,
        "period": alert.period,
        "period_start": alert.period_start.isoformat(),
        "level": alert.level,
        "spent_usd": str(alert.spent_usd),
        "limit_usd": str(alert.limit_usd),
        "suspended": alert.suspended,
        "url": link,
    }


async def notify_budget_alerts(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Send unsent budget alerts to the webhook. Returns how many were delivered."""
    url, secret = settings.approval_webhook_url, settings.approval_webhook_secret
    if not url or secret is None:
        return 0
    async with factory() as session:
        rows = (
            await session.execute(
                select(BudgetAlert, Agent.name)
                .join(Agent, Agent.id == BudgetAlert.agent_id)
                .where(BudgetAlert.notified_at.is_(None))
                .order_by(BudgetAlert.created_at)
                .limit(BATCH)
                .with_for_update(of=BudgetAlert, skip_locked=True)
            )
        ).all()
        if not rows:
            return 0
        own = client is None
        http = client or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
        sent: list[int] = []
        try:
            for alert, name in rows:
                body = json.dumps(
                    alert_payload(alert, str(name), settings.dashboard_url), separators=(",", ":")
                ).encode()
                timestamp = str(int(time.time()))
                try:
                    response = await http.post(
                        url,
                        content=body,
                        headers={
                            "Content-Type": "application/json",
                            "X-Reinly-Event": "budget.alert",
                            "X-Reinly-Timestamp": timestamp,
                            "X-Reinly-Signature": sign(secret.get_secret_value(), timestamp, body),
                        },
                    )
                    response.raise_for_status()
                    sent.append(alert.id)
                except httpx.HTTPError as error:  # retried on the next pass
                    logger.warning(
                        "budget webhook failed",
                        extra={"agent_id": alert.agent_id, "error": type(error).__name__},
                    )
        finally:
            if own:
                await http.aclose()
        await CostService(session).mark_notified(sent)
        await session.commit()
    return len(sent)
