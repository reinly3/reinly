"""Approval notifications (9.12, 9.13).

* Dashboard: ``approval.requested`` / ``approval.decided`` / ``approval.expired`` live events
  (written to the outbox with the approval, relayed to the tenant feed).
* Webhook (MVP, US-APR-06): a signed JSON POST to ``REINLY_APPROVAL_WEBHOOK_URL`` for every
  new approval. Email and Slack are Beta (04-mvp-scope.md).

The webhook body never contains the action's parameters (they may hold sensitive data):
only identifiers, the resource string, the category and a dashboard link. Signature:
``X-Reinly-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>`` with the
timestamp in ``X-Reinly-Timestamp``, so receivers can reject replays.

Delivery is at-least-once and best effort: a Redis ``SET NX`` marks an approval as notified,
and the mark is removed on failure so the next pass retries. Notifications are not on the
decision path; a failing webhook never changes an approval.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.core.config import Settings
from reinly_server.decision.models import DecisionRecord

logger = logging.getLogger("reinly.approvals.notify")
MARK_TTL_S = 7 * 24 * 3600
BATCH = 100
TIMEOUT_S = 5.0


def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def payload(
    approval: Approval, action: Action, agent_name: str, category: str, dashboard_url: str | None
) -> dict[str, Any]:
    link = f"{dashboard_url.rstrip('/')}/approvals/{approval.id}" if dashboard_url else None
    return {
        "type": "approval.requested",
        "approval_id": approval.id,
        "action_id": action.id,
        "agent_id": action.agent_id,
        "agent_name": agent_name,
        "action_type": action.type,
        "resource": action.resource,
        "category": category,
        "flagged": approval.flagged,
        "required_approvals": approval.required_approvals,
        "expires_at": approval.expires_at.isoformat(),
        "url": link,
    }


async def notify_pending(
    factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Send the webhook for pending approvals not notified yet. Returns how many were sent."""
    url = settings.approval_webhook_url
    secret = settings.approval_webhook_secret
    if not url or secret is None:
        return 0
    since = datetime.now(UTC) - timedelta(days=1)
    async with factory() as session:
        rows = (
            await session.execute(
                select(Approval, Action, Agent.name, DecisionRecord.category)
                .join(Action, Action.id == Approval.action_id)
                .join(Agent, Agent.id == Action.agent_id)
                .join(DecisionRecord, DecisionRecord.id == Approval.decision_id)
                .where(Approval.status == "pending", Approval.created_at >= since)
                .order_by(Approval.created_at)
                .limit(BATCH)
            )
        ).all()
    if not rows:
        return 0
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
    sent = 0
    try:
        for approval, action, name, category in rows:
            key = f"approval:notified:{approval.id}"
            if not await redis.set(key, "1", nx=True, ex=MARK_TTL_S):
                continue
            body = json.dumps(
                payload(approval, action, str(name), str(category), settings.dashboard_url),
                separators=(",", ":"),
            ).encode()
            timestamp = str(int(time.time()))
            try:
                response = await http.post(
                    url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-Reinly-Event": "approval.requested",
                        "X-Reinly-Timestamp": timestamp,
                        "X-Reinly-Signature": sign(secret.get_secret_value(), timestamp, body),
                    },
                )
                response.raise_for_status()
                sent += 1
            except httpx.HTTPError as error:
                await redis.delete(key)  # retry on the next pass
                logger.warning(
                    "approval webhook failed",
                    extra={"approval_id": approval.id, "error": type(error).__name__},
                )
    finally:
        if own_client:
            await http.aclose()
    return sent
