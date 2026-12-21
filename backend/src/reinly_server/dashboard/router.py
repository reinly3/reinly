"""Overview metrics for the dashboard (13.2.2, OpenAPI ``getOverviewMetrics``).

"Today" starts at local midnight in the ``tz`` query parameter (an IANA zone name). There is no
per-tenant time zone setting yet, so the default is UTC. Counts are read straight from
PostgreSQL on each request; the dashboard refreshes them when live events arrive. Cost is the
sum of priced LLM usage since that midnight (Phase 15), or null when nothing was reported.
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import SessionDep
from reinly_server.core.errors import ValidationFailedError
from reinly_server.costs.service import CostService
from reinly_server.decision.models import DecisionRecord

router = APIRouter(tags=["dashboard"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
CATEGORIES = ("LOW", "MEDIUM", "HIGH", "PROHIBITED")


class CategoryCounts(BaseModel):
    LOW: int
    MEDIUM: int
    HIGH: int
    PROHIBITED: int


class MetricsOverview(BaseModel):
    active_agents: int
    actions_today: int
    succeeded_today: int
    failed_today: int
    blocked_today: int
    success_rate: float | None
    pending_approvals: int
    category_counts_today: CategoryCounts
    cost_today_usd: float | None
    generated_at: datetime


def start_of_today(tz: str | None, now: datetime) -> datetime:
    """Local midnight in ``tz`` (default UTC), as an aware datetime."""
    try:
        zone = ZoneInfo(tz) if tz else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailedError(f"unknown time zone: {tz}") from exc
    local = now.astimezone(zone)
    return datetime.combine(local.date(), time.min, tzinfo=zone)


@router.get(
    "/v1/metrics/overview",
    operation_id="getOverviewMetrics",
    response_model=MetricsOverview,
)
async def overview(
    admin: AnyAdmin,
    session: SessionDep,
    tz: Annotated[str | None, Query(max_length=64)] = None,
) -> MetricsOverview:
    now = datetime.now(UTC)
    since = start_of_today(tz, now)
    tenant = admin.tenant_id

    active = await session.scalar(
        select(func.count())
        .select_from(Agent)
        .where(Agent.tenant_id == tenant, Agent.status == "active")
    )
    rows = await session.execute(
        select(Action.status, func.count())
        .where(Action.tenant_id == tenant, Action.received_at >= since)
        .group_by(Action.status)
    )
    by_status = {str(status): int(count) for status, count in rows.all()}
    pending = await session.scalar(
        select(func.count())
        .select_from(Approval)
        .where(
            Approval.tenant_id == tenant,
            Approval.status == "pending",
            Approval.expires_at > now,
        )
    )
    category_rows = await session.execute(
        select(DecisionRecord.category, func.count(func.distinct(DecisionRecord.action_id)))
        .where(DecisionRecord.tenant_id == tenant, DecisionRecord.decided_at >= since)
        .group_by(DecisionRecord.category)
    )
    by_category = {str(category): int(count) for category, count in category_rows.all()}

    cost = await CostService(session).cost_since(tenant, since)
    succeeded = by_status.get("succeeded", 0)
    failed = by_status.get("failed", 0)
    executed = succeeded + failed
    return MetricsOverview(
        active_agents=int(active or 0),
        actions_today=sum(by_status.values()),
        succeeded_today=succeeded,
        failed_today=failed,
        blocked_today=by_status.get("blocked", 0),
        success_rate=round(succeeded / executed, 4) if executed else None,
        pending_approvals=int(pending or 0),
        category_counts_today=CategoryCounts(**{c: by_category.get(c, 0) for c in CATEGORIES}),
        cost_today_usd=None if cost is None else float(cost),
        generated_at=now,
    )
