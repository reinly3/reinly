"""Background loops that run inside the API process (MVP; 03-sync-async-paths.md).

* **Audit sealer** (5.2.5): seals new audit rows into the hash chain every
  ``audit_seal_interval_ms`` and writes hourly signed checkpoints.
* **Outbox relay** (5.2.12): publishes committed live events to Redis Streams.
* **Partition maintenance** (5.2.10): keeps ``audit_partitions_ahead`` monthly audit
  partitions ready.
* **Approval sweeper** (9.4): expires overdue approvals and rejects pending approvals of
  agents that are no longer active (``SKIP LOCKED``, so replicas don't collide).
* **Approval notifier** (9.13): sends the approval webhook, if one is configured.
* **Budget sweep and notifier** (15.7, 15.14): checks budgets of agents with fresh usage
  (including usage the gateway recorded) and sends new budget alerts to the same webhook.
* **Integrations** (17.9, 17.10): posts pending approvals to Slack and updates them once
  decided; exports sealed audit entries to the SIEM (HTTPS JSON and/or syslog).
* **Metrics snapshot** (18.18): every 15 s, refreshes the governance gauges on ``/metrics``
  (pending approvals and their age, unsealed audit rows, outbox backlog, engaged global
  stops).
* **Analytics** (16.5, 16.6, 16.10): evaluates alert rules, sends fired alerts and last week's
  summary report to the webhook, and refreshes the daily risk rollup.
* **Privacy retention** (18.7): removes parameters, context and results of finished actions
  older than ``action_data_retention_days`` (``SKIP LOCKED``), and expired sessions.

Several API replicas can run these at once: the sealer takes a per-tenant advisory lock and
the relay uses ``SKIP LOCKED``. A failing pass is logged and retried on the next tick; none
of these loops is on the decision path.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.analytics.alerts import evaluate_alerts, notify_alerts
from reinly_server.analytics.reports import send_weekly_reports
from reinly_server.analytics.service import refresh_rollups
from reinly_server.approvals.notify import notify_pending
from reinly_server.approvals.service import ApprovalService
from reinly_server.audit.chain import seal_all
from reinly_server.core.config import Settings
from reinly_server.core.container import Container
from reinly_server.costs.notify import notify_budget_alerts, sweep_budgets
from reinly_server.events.service import publish_pending
from reinly_server.integrations.siem import export_once
from reinly_server.integrations.slack import enabled as slack_enabled
from reinly_server.integrations.slack import notify_slack

logger = logging.getLogger("reinly.workers")

PARTITION_CHECK_S = 6 * 3600
MAX_BACKOFF_S = 30.0
METRICS_SNAPSHOT_S = 15.0


async def _loop(name: str, interval_s: float, step: Callable[[], Awaitable[object]]) -> None:
    backoff = interval_s
    while True:
        try:
            await step()
            backoff = interval_s
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s pass failed", name)
            backoff = min(MAX_BACKOFF_S, max(backoff * 2, interval_s))
        await asyncio.sleep(backoff)


async def ensure_partitions(container: Container) -> int:
    if container.session_factory is None:
        return 0
    async with container.session_factory() as session, session.begin():
        created = await session.scalar(
            text("SELECT reinly.ensure_audit_partitions(:n)"),
            {"n": container.settings.audit_partitions_ahead},
        )
    return int(created or 0)


async def sweep_approvals(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session, session.begin():
        return await ApprovalService(session).expire_due()


async def purge_private_data(factory: async_sessionmaker[AsyncSession], settings: Settings) -> int:
    """Retention (18.7): one batch of old action data, and expired sessions."""
    from reinly_server.privacy.service import purge_action_data, purge_old_sessions

    purged = 0
    async with factory() as session, session.begin():
        if settings.action_data_retention_days is not None:
            result = await purge_action_data(
                session, settings.action_data_retention_days, batch=settings.privacy_purge_batch
            )
            purged = result.actions
        await purge_old_sessions(session, settings.session_retention_days)
    return purged


SNAPSHOT_SQL = text(
    """
    SELECT
      (SELECT count(*) FROM reinly.approvals WHERE status = 'pending') AS pending,
      (SELECT coalesce(extract(epoch FROM now() - min(created_at)), 0)
         FROM reinly.approvals WHERE status = 'pending') AS oldest_pending_s,
      (SELECT count(*) FROM reinly.audit_log WHERE hash IS NULL) AS unsealed,
      (SELECT count(*) FROM reinly.outbox_events WHERE published_at IS NULL) AS outbox,
      (SELECT count(*) FROM (
         SELECT DISTINCT ON (tenant_id) engaged FROM reinly.kill_switch_state
         WHERE agent_id IS NULL ORDER BY tenant_id, changed_at DESC) latest
       WHERE engaged) AS global_stops
    """
)


async def snapshot_metrics(factory: async_sessionmaker[AsyncSession], metrics: Any) -> None:
    """Governance gauges for /metrics and the alert rules (18.18). Read-only, indexed."""
    async with factory() as session:
        row = (await session.execute(SNAPSHOT_SQL)).one()
    metrics.pending_approvals.set(row.pending)
    metrics.oldest_pending_approval.set(float(row.oldest_pending_s))
    metrics.audit_unsealed.set(row.unsealed)
    metrics.outbox_backlog.set(row.outbox)
    metrics.global_stops.set(row.global_stops)
    metrics.snapshot_time.set(time.time())


async def refresh_analytics(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as session, session.begin():
        await refresh_rollups(session)
    return True


class Workers:
    def __init__(self, container: Container) -> None:
        self.container = container
        self.tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        settings, container = self.container.settings, self.container
        factory = container.session_factory
        if factory is None:
            return
        if settings.audit_sealer_enabled:

            async def seal() -> object:
                return await seal_all(
                    factory,
                    container.checkpoint_signer,
                    batch=settings.audit_seal_batch,
                    checkpoint_interval_s=settings.audit_checkpoint_interval_s,
                )

            self._spawn("audit-sealer", settings.audit_seal_interval_ms / 1000, seal)
            self._spawn("audit-partitions", PARTITION_CHECK_S, lambda: ensure_partitions(container))
        if settings.outbox_relay_enabled and container.redis is not None:
            redis = container.redis

            async def relay() -> object:
                return await publish_pending(factory, redis)

            self._spawn("outbox-relay", settings.outbox_relay_interval_ms / 1000, relay)
        if settings.approval_sweeper_enabled:

            async def sweep() -> object:
                return await sweep_approvals(factory)

            self._spawn("approval-sweeper", settings.approval_sweep_interval_ms / 1000, sweep)
        if settings.approval_webhook_url and container.redis is not None:
            notify_redis = container.redis

            async def notify() -> object:
                return await notify_pending(factory, notify_redis, settings)

            self._spawn("approval-notifier", settings.approval_notify_interval_ms / 1000, notify)

            async def budget_alerts() -> object:
                return await notify_budget_alerts(factory, settings)

            self._spawn(
                "budget-notifier", settings.approval_notify_interval_ms / 1000, budget_alerts
            )

            async def alert_notify() -> object:
                return await notify_alerts(factory, settings)

            async def weekly() -> object:
                return await send_weekly_reports(factory, settings)

            self._spawn("alert-notifier", settings.approval_notify_interval_ms / 1000, alert_notify)
            self._spawn("weekly-report", settings.weekly_report_check_interval_ms / 1000, weekly)

        async def budgets() -> object:
            return await sweep_budgets(container)

        self._spawn("budget-sweep", settings.budget_check_interval_ms / 1000, budgets)

        async def alerts() -> object:
            return await evaluate_alerts(factory)

        async def rollups() -> object:
            return await refresh_analytics(factory)

        self._spawn("alert-rules", settings.alert_check_interval_ms / 1000, alerts)
        if slack_enabled(settings):

            async def slack_notify() -> object:
                return await notify_slack(container)

            self._spawn("slack-notifier", settings.slack_notify_interval_ms / 1000, slack_notify)
        if settings.siem_http_url or settings.siem_syslog_address:

            async def siem() -> object:
                return await export_once(factory, settings)

            self._spawn("siem-export", settings.siem_export_interval_ms / 1000, siem)
        self._spawn("analytics-rollup", settings.analytics_refresh_interval_ms / 1000, rollups)
        if container.metrics is not None and settings.metrics_enabled:
            metrics = container.metrics

            async def snapshot() -> object:
                await snapshot_metrics(factory, metrics)
                return None

            self._spawn("metrics-snapshot", METRICS_SNAPSHOT_S, snapshot)

        async def privacy() -> object:
            return await purge_private_data(factory, settings)

        self._spawn("privacy-retention", settings.privacy_purge_interval_ms / 1000, privacy)

    def _spawn(self, name: str, interval_s: float, step: Callable[[], Awaitable[object]]) -> None:
        self.tasks.append(asyncio.create_task(_loop(name, interval_s, step), name=name))

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.tasks.clear()
