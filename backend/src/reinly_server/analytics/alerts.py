"""Alert rules (16.5): thresholds on governance metrics, turned into notifications.

A worker evaluates every enabled rule each ``alert_check_interval_ms``. A rule fires when its
metric's value over the rule's window is at or above its threshold and the rule is outside its
cooldown. A firing is an ``alert_events`` row, a live ``alert.fired`` event and an audit entry;
the notifier sends each event once to the notification webhook (``X-Reinly-Event: alert.fired``).

Alerting is observation, not enforcement: nothing here blocks or allows an action, so an error
evaluating one rule is logged and skipped (the next pass retries) rather than failing closed.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.actions.models import Action
from reinly_server.analytics.models import AlertEvent, AlertRule
from reinly_server.analytics.service import AnalyticsService
from reinly_server.approvals.models import Approval
from reinly_server.approvals.notify import TIMEOUT_S, sign
from reinly_server.audit.service import AuditService
from reinly_server.core.config import Settings
from reinly_server.core.errors import ConflictError, NotFoundError
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.costs.models import LlmUsage
from reinly_server.decision.models import DecisionRecord
from reinly_server.events.service import EventService

logger = logging.getLogger("reinly.analytics")
BATCH = 100
MAX_RULES_PER_TENANT = 100


@dataclass(frozen=True)
class Measurement:
    value: Decimal | None  # None: nothing to measure (e.g. an average over no decisions)
    detail: dict[str, Any]


class AlertService(Service):
    # ------------------------------------------------------------------ CRUD

    async def list_rules(self, tenant_id: str) -> list[AlertRule]:
        rows = await self.session.scalars(
            select(AlertRule).where(AlertRule.tenant_id == tenant_id).order_by(AlertRule.name)
        )
        return list(rows)

    async def get_rule(self, tenant_id: str, rule_id: str) -> AlertRule:
        rule = await self.session.get(AlertRule, rule_id)
        if rule is None or rule.tenant_id != tenant_id:
            raise NotFoundError("alert rule not found")
        return rule

    async def _name_taken(self, tenant_id: str, name: str, other_than: str | None = None) -> bool:
        q = select(AlertRule.id).where(AlertRule.tenant_id == tenant_id, AlertRule.name == name)
        if other_than:
            q = q.where(AlertRule.id != other_than)
        return (await self.session.scalar(q)) is not None

    async def create_rule(self, tenant_id: str, user_id: str, values: dict[str, Any]) -> AlertRule:
        count = await self.session.scalar(
            select(func.count()).select_from(AlertRule).where(AlertRule.tenant_id == tenant_id)
        )
        if int(count or 0) >= MAX_RULES_PER_TENANT:
            raise ConflictError(f"at most {MAX_RULES_PER_TENANT} alert rules per tenant")
        if await self._name_taken(tenant_id, values["name"]):
            raise ConflictError("an alert rule with this name already exists")
        rule = AlertRule(id=new_id("alr"), tenant_id=tenant_id, created_by=user_id, **values)
        self.session.add(rule)
        await self.session.flush()
        await self._audit(tenant_id, user_id, "alert_rule.created", rule)
        return rule

    async def update_rule(
        self, tenant_id: str, user_id: str, rule_id: str, values: dict[str, Any]
    ) -> AlertRule:
        rule = await self.get_rule(tenant_id, rule_id)
        if "name" in values and await self._name_taken(tenant_id, values["name"], rule.id):
            raise ConflictError("an alert rule with this name already exists")
        for key, value in values.items():
            setattr(rule, key, value)
        rule.updated_at = datetime.now(UTC)
        await self.session.flush()
        await self._audit(tenant_id, user_id, "alert_rule.updated", rule)
        return rule

    async def delete_rule(self, tenant_id: str, user_id: str, rule_id: str) -> None:
        rule = await self.get_rule(tenant_id, rule_id)
        await self._audit(tenant_id, user_id, "alert_rule.deleted", rule)
        await self.session.delete(rule)
        await self.session.flush()

    async def _audit(self, tenant_id: str, user_id: str, event: str, rule: AlertRule) -> None:
        await AuditService(self.session).record(
            tenant_id=tenant_id,
            event_type=event,
            actor_type="user",
            actor_id=user_id,
            subject_type="alert_rule",
            subject_id=rule.id,
            data={
                "name": rule.name,
                "metric": rule.metric,
                "threshold": decimal_text(rule.threshold),
                "agent_id": rule.agent_id,
                "enabled": rule.enabled,
            },
        )

    async def events(
        self, tenant_id: str, limit: int, rule_id: str | None = None
    ) -> list[tuple[AlertEvent, str]]:
        q = (
            select(AlertEvent, AlertRule.name)
            .join(AlertRule, AlertRule.id == AlertEvent.rule_id)
            .where(AlertEvent.tenant_id == tenant_id)
            .order_by(AlertEvent.fired_at.desc(), AlertEvent.id.desc())
            .limit(limit)
        )
        if rule_id:
            q = q.where(AlertEvent.rule_id == rule_id)
        return [(e, str(n)) for e, n in (await self.session.execute(q)).all()]

    # ------------------------------------------------------------------ evaluation

    async def measure(self, rule: AlertRule, now: datetime) -> Measurement:
        start = now - timedelta(minutes=rule.window_minutes)
        t, agent = rule.tenant_id, rule.agent_id
        metric = rule.metric
        if metric in ("action_count", "blocked_count"):
            q = (
                select(func.count())
                .select_from(Action)
                .where(Action.tenant_id == t, Action.received_at >= start, Action.received_at < now)
            )
            if metric == "blocked_count":
                q = q.where(Action.status == "blocked")
            if agent:
                q = q.where(Action.agent_id == agent)
            return Measurement(Decimal(int(await self.session.scalar(q) or 0)), {})
        if metric in ("high_risk_count", "avg_risk_score"):
            agg = (
                func.count().filter(DecisionRecord.category.in_(("HIGH", "PROHIBITED")))
                if metric == "high_risk_count"
                else func.avg(DecisionRecord.risk_score)
            )
            dq = (
                select(agg, func.count())
                .select_from(DecisionRecord)
                .where(
                    DecisionRecord.tenant_id == t,
                    DecisionRecord.decided_at >= start,
                    DecisionRecord.decided_at < now,
                )
            )
            if agent:
                dq = dq.join(Action, Action.id == DecisionRecord.action_id).where(
                    Action.agent_id == agent
                )
            value, n = (await self.session.execute(dq)).one()
            if value is None:
                return Measurement(None, {"decisions": 0})
            return Measurement(Decimal(str(round(float(value), 4))), {"decisions": int(n)})
        if metric in ("pending_approvals", "oldest_pending_approval_minutes"):
            age = func.max(func.extract("epoch", now - Approval.created_at) / 60)
            aq = (
                select(func.count(), age)
                .select_from(Approval)
                .where(Approval.tenant_id == t, Approval.status == "pending")
            )
            if agent:
                aq = aq.join(Action, Action.id == Approval.action_id).where(
                    Action.agent_id == agent
                )
            n, oldest = (await self.session.execute(aq)).one()
            if metric == "pending_approvals":
                return Measurement(Decimal(int(n)), {})
            if oldest is None:
                return Measurement(None, {"pending": 0})
            return Measurement(Decimal(str(round(float(oldest), 1))), {"pending": int(n)})
        if metric == "cost_usd":
            cq = select(func.coalesce(func.sum(LlmUsage.cost_usd), 0)).where(
                LlmUsage.tenant_id == t, LlmUsage.occurred_at >= start, LlmUsage.occurred_at < now
            )
            if agent:
                cq = cq.where(LlmUsage.agent_id == agent)
            return Measurement(Decimal(str(await self.session.scalar(cq) or 0)), {})
        if metric == "anomalies":
            found = await AnalyticsService(self.session).anomalies(
                t, now=now, window_minutes=rule.window_minutes
            )
            if agent:
                found = [a for a in found if a["agent_id"] == agent]
            return Measurement(Decimal(len(found)), {"anomalies": found[:10]})
        raise ValueError(f"unknown metric {metric}")  # the DB constraint keeps this unreachable

    async def evaluate(self, now: datetime | None = None) -> int:
        """Evaluate every enabled rule once. Returns how many fired."""
        now = now or datetime.now(UTC)
        rules = await self.session.scalars(
            select(AlertRule)
            .where(AlertRule.enabled.is_(True))
            .order_by(AlertRule.id)
            .with_for_update(skip_locked=True)
        )
        fired = 0
        for rule in list(rules):
            if rule.last_fired_at and rule.last_fired_at > now - timedelta(
                minutes=rule.cooldown_minutes
            ):
                continue
            try:
                async with self.session.begin_nested():
                    m = await self.measure(rule, now)
            except Exception as error:
                logger.warning(
                    "alert rule failed", extra={"rule_id": rule.id, "error": repr(error)}
                )
                continue
            if m.value is None or m.value < rule.threshold:
                continue
            await self._fire(rule, m, now)
            fired += 1
        return fired

    async def _fire(self, rule: AlertRule, m: Measurement, now: datetime) -> None:
        if m.value is None:  # evaluate() only fires measured values
            return
        event = AlertEvent(
            tenant_id=rule.tenant_id,
            rule_id=rule.id,
            value=m.value,
            threshold=rule.threshold,
            detail=json.loads(json.dumps(m.detail, default=str)),
            fired_at=now,
        )
        self.session.add(event)
        rule.last_fired_at = now
        await self.session.flush()
        data = {
            "rule_id": rule.id,
            "name": rule.name,
            "metric": rule.metric,
            "agent_id": rule.agent_id,
            "value": decimal_text(m.value),
            "threshold": decimal_text(rule.threshold),
            "window_minutes": rule.window_minutes,
        }
        await EventService(self.session).emit(
            tenant_id=rule.tenant_id, event_type="alert.fired", data=data, agent_id=rule.agent_id
        )
        await AuditService(self.session).record(
            tenant_id=rule.tenant_id,
            event_type="alert.fired",
            actor_type="system",
            actor_id="system:alerts",
            subject_type="alert_rule",
            subject_id=rule.id,
            data=data,
        )


def decimal_text(value: Decimal) -> str:
    """'5.0000' -> '5', '2.5000' -> '2.5' (no exponent)."""
    return format(value.normalize(), "f")


def alert_payload(event: AlertEvent, rule: AlertRule, dashboard_url: str | None) -> dict[str, Any]:
    return {
        "type": "alert.fired",
        "rule_id": rule.id,
        "name": rule.name,
        "metric": rule.metric,
        "agent_id": rule.agent_id,
        "value": decimal_text(event.value),
        "threshold": decimal_text(event.threshold),
        "window_minutes": rule.window_minutes,
        "fired_at": event.fired_at.isoformat(),
        "detail": event.detail,
        "url": f"{dashboard_url.rstrip('/')}/alerts" if dashboard_url else None,
    }


async def post_signed(
    http: httpx.AsyncClient, url: str, secret: str, event: str, payload: dict[str, Any]
) -> None:
    """POST a JSON body signed like the approval webhook. Raises httpx.HTTPError on failure."""
    body = json.dumps(payload, separators=(",", ":"), default=str).encode()
    timestamp = str(int(time.time()))
    response = await http.post(
        url,
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Reinly-Event": event,
            "X-Reinly-Timestamp": timestamp,
            "X-Reinly-Signature": sign(secret, timestamp, body),
        },
    )
    response.raise_for_status()


async def evaluate_alerts(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session, session.begin():
        return await AlertService(session).evaluate()


async def notify_alerts(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Send unsent alert events to the webhook. Returns how many were delivered."""
    url, secret = settings.approval_webhook_url, settings.approval_webhook_secret
    if not url or secret is None:
        return 0
    async with factory() as session:
        rows = (
            await session.execute(
                select(AlertEvent, AlertRule)
                .join(AlertRule, AlertRule.id == AlertEvent.rule_id)
                .where(AlertEvent.notified_at.is_(None))
                .order_by(AlertEvent.fired_at)
                .limit(BATCH)
                .with_for_update(of=AlertEvent, skip_locked=True)
            )
        ).all()
        if not rows:
            return 0
        own = client is None
        http = client or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
        sent: list[int] = []
        try:
            for event, rule in rows:
                try:
                    await post_signed(
                        http,
                        url,
                        secret.get_secret_value(),
                        "alert.fired",
                        alert_payload(event, rule, settings.dashboard_url),
                    )
                    sent.append(event.id)
                except httpx.HTTPError as error:  # retried on the next pass
                    logger.warning(
                        "alert webhook failed",
                        extra={"rule_id": rule.id, "error": type(error).__name__},
                    )
        finally:
            if own:
                await http.aclose()
        if sent:
            await session.execute(
                update(AlertEvent)
                .where(AlertEvent.id.in_(sent))
                .values(notified_at=datetime.now(UTC))
            )
        await session.commit()
    return len(sent)
