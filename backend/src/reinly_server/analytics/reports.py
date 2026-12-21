"""Weekly summary report (16.6).

The report covers one ISO week (Monday 00:00 UTC to the next Monday). It is available on demand
as JSON or Markdown (``GET /v1/analytics/reports/weekly``), and a worker sends last week's report
once per tenant to the notification webhook (``X-Reinly-Event: report.weekly``); a tenant
with no actions that week gets no message. There's no SMTP
yet: a mail relay behind the webhook turns it into email. ``report_runs`` remembers what was sent.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reinly_server.actions.models import Action
from reinly_server.analytics.alerts import post_signed
from reinly_server.analytics.models import AlertEvent, ReportRun
from reinly_server.analytics.service import AnalyticsService, Window
from reinly_server.approvals.notify import TIMEOUT_S
from reinly_server.core.config import Settings
from reinly_server.costs.models import LlmUsage
from reinly_server.tenancy.models import Tenant

logger = logging.getLogger("reinly.analytics")


def iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def week_window(week: str) -> Window:
    year, number = int(week[:4]), int(week[6:])
    monday = date.fromisocalendar(year, number, 1)
    return Window(monday, monday + timedelta(days=6))


def last_week(now: datetime) -> str:
    return iso_week(now.date() - timedelta(days=7))


async def build_report(session: AsyncSession, tenant_id: str, week: str) -> dict[str, Any]:
    window = week_window(week)
    analytics = AnalyticsService(session)
    risk = await analytics.risk_over_time(tenant_id, window, live=True)
    statuses = {
        str(s): int(n)
        for s, n in (
            await session.execute(
                select(Action.status, func.count())
                .where(
                    Action.tenant_id == tenant_id,
                    Action.received_at >= window.start,
                    Action.received_at < window.end,
                )
                .group_by(Action.status)
            )
        ).all()
    }
    totals = {c: sum(d[c] for d in risk["days"]) for c in ("LOW", "MEDIUM", "HIGH", "PROHIBITED")}
    cost = await session.scalar(
        select(func.coalesce(func.sum(LlmUsage.cost_usd), 0)).where(
            LlmUsage.tenant_id == tenant_id,
            LlmUsage.occurred_at >= window.start,
            LlmUsage.occurred_at < window.end,
        )
    )
    alerts = await session.scalar(
        select(func.count()).where(
            AlertEvent.tenant_id == tenant_id,
            AlertEvent.fired_at >= window.start,
            AlertEvent.fired_at < window.end,
        )
    )
    return {
        "week": week,
        "from": window.first,
        "to": window.last,
        "actions": sum(statuses.values()),
        "by_status": statuses,
        "by_category": totals,
        "approvals": await analytics.approval_stats(tenant_id, window),
        "top": await analytics.top_risks(tenant_id, window, 5),
        "blocked": await analytics.blocked_summary(tenant_id, window),
        "cost_usd": str(Decimal(str(cost or 0)).quantize(Decimal("0.01"))),
        "alerts_fired": int(alerts or 0),
    }


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(report: dict[str, Any]) -> str:
    cats = report["by_category"]
    apr = report["approvals"]
    rate = "n/a" if apr["approve_rate"] is None else f"{apr['approve_rate'] * 100:.0f}%"
    p50 = apr["response_minutes"]["p50"]
    lines = [
        f"# Reinly weekly summary, {report['week']}",
        "",
        f"{report['from']} to {report['to']} (UTC)",
        "",
        "## Activity",
        "",
        f"- Actions proposed: {report['actions']}",
        f"- Risk: {cats['LOW']} low, {cats['MEDIUM']} medium, {cats['HIGH']} high, "
        f"{cats['PROHIBITED']} prohibited",
        f"- Blocked: {report['blocked']['blocked']}",
        f"- LLM cost: ${report['cost_usd']}",
        f"- Alerts fired: {report['alerts_fired']}",
        "",
        "## Approvals",
        "",
        f"- Requests: {apr['total']} ({apr['approved']} approved, {apr['rejected']} rejected, "
        f"{apr['expired']} expired)",
        f"- Approve rate: {rate}",
        f"- Median response: {'n/a' if p50 is None else f'{p50:.0f} min'}",
        "",
        "## Riskiest agents",
        "",
    ]
    agents = report["top"]["agents"]
    if agents:
        lines += ["| Agent | High | Prohibited | Avg score |", "| --- | --: | --: | --: |"]
        lines += [
            f"| {_md_escape(a['name'])} | {a['high']} | {a['prohibited']} | {a['avg_score']} |"
            for a in agents
        ]
    else:
        lines.append("No high-risk or prohibited actions this week.")
    reasons = report["blocked"]["by_reason"]
    if reasons:
        lines += ["", "## Why actions were blocked", ""]
        lines += [f"- {_md_escape(str(r['reason_code']))}: {r['count']}" for r in reasons[:10]]
    return "\n".join(lines) + "\n"


async def send_weekly_reports(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    now: datetime | None = None,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Send last week's report to every tenant not sent yet. Returns how many were sent."""
    url, secret = settings.approval_webhook_url, settings.approval_webhook_secret
    if not url or secret is None:
        return 0
    week = last_week(now or datetime.now(UTC))
    sent = 0
    own = client is None
    http = client or httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
    try:
        async with factory() as session:
            done = select(ReportRun.tenant_id).where(ReportRun.week == week)
            tenants = list(await session.scalars(select(Tenant.id).where(Tenant.id.not_in(done))))
        for tenant_id in tenants:
            async with factory() as session, session.begin():
                claimed = await session.execute(
                    insert(ReportRun)
                    .values(tenant_id=tenant_id, week=week)
                    .on_conflict_do_nothing()
                    .returning(ReportRun.tenant_id)
                )
                if claimed.first() is None:  # another worker has it
                    continue
                report = await build_report(session, tenant_id, week)
                if report["actions"] == 0:  # nothing to say: remember the week, send nothing
                    continue
                payload = {
                    "type": "report.weekly",
                    "tenant_id": tenant_id,
                    "report": report,
                    "markdown": to_markdown(report),
                }
                try:
                    await post_signed(
                        http, url, secret.get_secret_value(), "report.weekly", payload
                    )
                except httpx.HTTPError as error:
                    logger.warning("weekly report webhook failed", extra={"error": repr(error)})
                    raise  # rolls back the claim so the next pass retries
                sent += 1
    except httpx.HTTPError:
        pass
    finally:
        if own:
            await http.aclose()
    return sent
