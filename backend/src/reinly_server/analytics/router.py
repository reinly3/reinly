"""Analytics and alerting API (16.1-16.10). See docs/architecture/23-analytics.md."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.agents.models import Agent
from reinly_server.analytics.alerts import AlertService, decimal_text
from reinly_server.analytics.models import AlertEvent, AlertRule
from reinly_server.analytics.reports import build_report, iso_week, last_week, to_markdown
from reinly_server.analytics.service import AnalyticsService, Window, cache
from reinly_server.auth.deps import require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.deps import SessionDep
from reinly_server.core.errors import NotFoundError, ValidationFailedError

router = APIRouter(tags=["analytics"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]
MAX_DAYS = 366
DEFAULT_DAYS = 30
AgentId = Annotated[str, Field(pattern=r"^agt_[0-9A-HJKMNP-TV-Z]{26}$")]
Metric = Literal[
    "action_count",
    "blocked_count",
    "high_risk_count",
    "avg_risk_score",
    "pending_approvals",
    "oldest_pending_approval_minutes",
    "cost_usd",
    "anomalies",
]


def window(
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: Annotated[date | None, Query()] = None,
) -> Window:
    """Whole UTC days; defaults to the last 30 days including today."""
    last = to or datetime.now(UTC).date()
    first = from_ or last - timedelta(days=DEFAULT_DAYS - 1)
    if first > last:
        raise ValidationFailedError("'from' must not be after 'to'")
    if (last - first).days + 1 > MAX_DAYS:
        raise ValidationFailedError(f"the range can be at most {MAX_DAYS} days")
    return Window(first, last)


Range = Annotated[Window, Depends(window)]


# ------------------------------------------------------------------ 16.1 risk over time


class CategoryCounts(BaseModel):
    LOW: int
    MEDIUM: int
    HIGH: int
    PROHIBITED: int
    actions: int
    avg_score: float | None


class RiskDay(CategoryCounts):
    date: date


class RiskAgent(CategoryCounts):
    agent_id: str
    name: str
    max_score: int


class RiskDistribution(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: date = Field(alias="from")
    to: date
    rollup_refreshed_at: datetime | None
    days: list[RiskDay]
    agents: list[RiskAgent]


@router.get(
    "/v1/analytics/risk",
    operation_id="getRiskDistribution",
    summary="Risk distribution per day and per agent",
    response_model=RiskDistribution,
    response_model_by_alias=True,
)
async def get_risk_distribution(
    admin: AnyAdmin,
    session: SessionDep,
    rng: Range,
    agent_id: Annotated[str | None, Query(pattern=r"^agt_[0-9A-HJKMNP-TV-Z]{26}$")] = None,
) -> Any:
    key = ("risk", admin.tenant_id, rng, agent_id)
    return await cache.get(
        key, lambda: AnalyticsService(session).risk_over_time(admin.tenant_id, rng, agent_id)
    )


# ------------------------------------------------------------------ 16.2 top risks


class TopAgent(BaseModel):
    agent_id: str
    name: str
    actions: int
    high: int
    prohibited: int
    avg_score: float
    max_score: int


class TopTarget(BaseModel):
    resource: str
    actions: int
    high: int
    prohibited: int
    avg_score: float
    agents: int


class TopRisks(BaseModel):
    agents: list[TopAgent]
    targets: list[TopTarget]


@router.get(
    "/v1/analytics/top-risks",
    operation_id="getTopRisks",
    summary="Agents and targets with the most high-risk and prohibited actions",
    response_model=TopRisks,
)
async def get_top_risks(
    admin: AnyAdmin,
    session: SessionDep,
    rng: Range,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> Any:
    return await cache.get(
        ("top", admin.tenant_id, rng, limit),
        lambda: AnalyticsService(session).top_risks(admin.tenant_id, rng, limit),
    )


# ------------------------------------------------------------------ 16.3 blocked and flagged


class ReasonCount(BaseModel):
    reason_code: str | None
    count: int


class RuleCount(BaseModel):
    policy: str | None
    rule_id: str | None
    count: int


class AgentCount(BaseModel):
    agent_id: str
    name: str
    count: int


class BlockedSummary(BaseModel):
    blocked: int
    by_reason: list[ReasonCount]
    by_rule: list[RuleCount]
    by_agent: list[AgentCount]
    flagged_approvals: dict[str, int]


@router.get(
    "/v1/analytics/blocked",
    operation_id="getBlockedSummary",
    summary="Why actions were blocked, and what happened to flagged approvals",
    response_model=BlockedSummary,
)
async def get_blocked_summary(admin: AnyAdmin, session: SessionDep, rng: Range) -> Any:
    return await cache.get(
        ("blocked", admin.tenant_id, rng),
        lambda: AnalyticsService(session).blocked_summary(admin.tenant_id, rng),
    )


# ------------------------------------------------------------------ 16.4 anomalies


class Anomaly(BaseModel):
    agent_id: str
    name: str
    kind: Literal["rate", "risk"]
    current: float
    baseline: float
    detail: str


class AnomalyList(BaseModel):
    window_minutes: int
    baseline_days: int
    data: list[Anomaly]


@router.get(
    "/v1/analytics/anomalies",
    operation_id="listAnomalies",
    summary="Agents whose action rate or risk is far above their own baseline",
    response_model=AnomalyList,
)
async def list_anomalies(
    admin: AnyAdmin,
    session: SessionDep,
    window_minutes: Annotated[int, Query(ge=5, le=1440)] = 60,
    baseline_days: Annotated[int, Query(ge=1, le=30)] = 7,
) -> Any:
    found = await cache.get(
        ("anomalies", admin.tenant_id, window_minutes, baseline_days),
        lambda: AnalyticsService(session).anomalies(
            admin.tenant_id, window_minutes=window_minutes, baseline_days=baseline_days
        ),
    )
    return {"window_minutes": window_minutes, "baseline_days": baseline_days, "data": found}


# ------------------------------------------------------------------ 16.7 approvals


class ResponseMinutes(BaseModel):
    p50: float | None
    p90: float | None
    mean: float | None


class ApprovalCategory(BaseModel):
    category: str
    flagged: bool
    approved: int
    rejected: int
    expired: int
    other: int


class ApproverStats(BaseModel):
    user_id: str
    name: str
    approved: int
    rejected: int
    median_minutes: float | None


class ApprovalStats(BaseModel):
    total: int
    approved: int
    rejected: int
    expired: int
    cancelled: int
    pending: int
    approve_rate: float | None
    response_minutes: ResponseMinutes
    by_category: list[ApprovalCategory]
    by_approver: list[ApproverStats]


@router.get(
    "/v1/analytics/approvals",
    operation_id="getApprovalStats",
    summary="Approval volumes, outcomes and response times",
    response_model=ApprovalStats,
)
async def get_approval_stats(admin: AnyAdmin, session: SessionDep, rng: Range) -> Any:
    return await cache.get(
        ("approvals", admin.tenant_id, rng),
        lambda: AnalyticsService(session).approval_stats(admin.tenant_id, rng),
    )


# ------------------------------------------------------------------ 16.8 policy effectiveness


class RuleMatches(BaseModel):
    policy: str | None
    rule_id: str | None
    effect: str | None
    enforcement: str | None
    matches: int
    last_matched_at: datetime | None


class UnusedRule(BaseModel):
    policy: str
    rule_id: str
    effect: str | None
    enforcement: str | None


class PolicyEffectiveness(BaseModel):
    decisions: int
    rules: list[RuleMatches]
    never_triggered: list[UnusedRule]


@router.get(
    "/v1/analytics/policies",
    operation_id="getPolicyEffectiveness",
    summary="Most-matched policy rules, and rules in force that never matched",
    response_model=PolicyEffectiveness,
)
async def get_policy_effectiveness(admin: AnyAdmin, session: SessionDep, rng: Range) -> Any:
    return await cache.get(
        ("policies", admin.tenant_id, rng),
        lambda: AnalyticsService(session).policy_effectiveness(admin.tenant_id, rng),
    )


# ------------------------------------------------------------------ 16.9 tuning suggestions


class TuningSuggestion(BaseModel):
    kind: Literal["lower_weight", "raise_weight", "never_fired", "medium_threshold"]
    rule_id: str | None
    approved: int
    rejected: int
    message: str


class RiskTuning(BaseModel):
    decisions: int
    suggestions: list[TuningSuggestion]


@router.get(
    "/v1/analytics/risk-tuning",
    operation_id="getRiskTuning",
    summary="Risk weight tuning suggestions (never applied automatically)",
    response_model=RiskTuning,
)
async def get_risk_tuning(admin: AnyAdmin, session: SessionDep, rng: Range) -> Any:
    return await cache.get(
        ("tuning", admin.tenant_id, rng),
        lambda: AnalyticsService(session).risk_tuning(admin.tenant_id, rng),
    )


# ------------------------------------------------------------------ 16.6 weekly report


@router.get(
    "/v1/analytics/reports/weekly",
    operation_id="getWeeklyReport",
    summary="Weekly summary report (JSON or Markdown)",
    response_model=None,
)
async def get_weekly_report(
    admin: AnyAdmin,
    session: SessionDep,
    week: Annotated[str | None, Query(pattern=r"^[0-9]{4}-W[0-9]{2}$")] = None,
    format: Annotated[Literal["json", "markdown"], Query()] = "json",
) -> Any:
    now = datetime.now(UTC)
    week = week or last_week(now)
    try:
        start = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
    except ValueError as error:
        raise ValidationFailedError("'week' is not a valid ISO week") from error
    if week > iso_week(now.date()) or start.year < 2000:
        raise ValidationFailedError("'week' must not be in the future")
    report = await build_report(session, admin.tenant_id, week)
    if format == "markdown":
        return Response(
            to_markdown(report),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="reinly-{week}.md"'},
        )
    return report


# ------------------------------------------------------------------ 16.5 alert rules


class AlertRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    metric: Metric
    agent_id: AgentId | None = None
    threshold: Decimal = Field(gt=0, le=Decimal("9999999999"), decimal_places=4)
    window_minutes: int = Field(default=60, ge=5, le=10080)
    cooldown_minutes: int = Field(default=60, ge=5, le=10080)
    enabled: bool = True


class AlertRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    threshold: Decimal | None = Field(
        default=None, gt=0, le=Decimal("9999999999"), decimal_places=4
    )
    window_minutes: int | None = Field(default=None, ge=5, le=10080)
    cooldown_minutes: int | None = Field(default=None, ge=5, le=10080)
    enabled: bool | None = None


class AlertRuleOut(BaseModel):
    id: str
    name: str
    metric: str
    agent_id: str | None
    threshold: str
    window_minutes: int
    cooldown_minutes: int
    enabled: bool
    created_by: str
    created_at: datetime
    updated_at: datetime
    last_fired_at: datetime | None


class AlertRuleList(BaseModel):
    data: list[AlertRuleOut]


def rule_out(rule: AlertRule) -> AlertRuleOut:
    return AlertRuleOut(
        id=rule.id,
        name=rule.name,
        metric=rule.metric,
        agent_id=rule.agent_id,
        threshold=decimal_text(rule.threshold),
        window_minutes=rule.window_minutes,
        cooldown_minutes=rule.cooldown_minutes,
        enabled=rule.enabled,
        created_by=rule.created_by,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
        last_fired_at=rule.last_fired_at,
    )


@router.get(
    "/v1/alert-rules",
    operation_id="listAlertRules",
    summary="List alert rules",
    response_model=AlertRuleList,
)
async def list_alert_rules(admin: AnyAdmin, session: SessionDep) -> Any:
    return {"data": [rule_out(r) for r in await AlertService(session).list_rules(admin.tenant_id)]}


@router.post(
    "/v1/alert-rules",
    operation_id="createAlertRule",
    summary="Create an alert rule",
    status_code=201,
    response_model=AlertRuleOut,
)
async def create_alert_rule(admin: SuperAdmin, session: SessionDep, body: AlertRuleIn) -> Any:
    if body.agent_id is not None:
        agent = await session.get(Agent, body.agent_id)
        if agent is None or agent.tenant_id != admin.tenant_id:
            raise NotFoundError("agent not found")
    rule = await AlertService(session).create_rule(
        admin.tenant_id, admin.user_id, body.model_dump()
    )
    await session.refresh(rule)
    return rule_out(rule)


@router.patch(
    "/v1/alert-rules/{rule_id}",
    operation_id="updateAlertRule",
    summary="Change an alert rule",
    response_model=AlertRuleOut,
)
async def update_alert_rule(
    admin: SuperAdmin, session: SessionDep, rule_id: str, body: AlertRulePatch
) -> Any:
    values = body.model_dump(exclude_unset=True)
    for key in ("name", "threshold", "window_minutes", "cooldown_minutes", "enabled"):
        if key in values and values[key] is None:
            raise ValidationFailedError(f"'{key}' cannot be null")
    rule = await AlertService(session).update_rule(admin.tenant_id, admin.user_id, rule_id, values)
    await session.refresh(rule)
    return rule_out(rule)


@router.delete(
    "/v1/alert-rules/{rule_id}",
    operation_id="deleteAlertRule",
    summary="Delete an alert rule and its history",
    status_code=204,
    response_model=None,
)
async def delete_alert_rule(admin: SuperAdmin, session: SessionDep, rule_id: str) -> Response:
    await AlertService(session).delete_rule(admin.tenant_id, admin.user_id, rule_id)
    return Response(status_code=204)


class AlertEventOut(BaseModel):
    id: int
    rule_id: str
    rule_name: str
    value: str
    threshold: str
    detail: dict[str, Any]
    fired_at: datetime
    notified_at: datetime | None


class AlertEventList(BaseModel):
    data: list[AlertEventOut]


def event_out(event: AlertEvent, name: str) -> AlertEventOut:
    return AlertEventOut(
        id=event.id,
        rule_id=event.rule_id,
        rule_name=name,
        value=decimal_text(event.value),
        threshold=decimal_text(event.threshold),
        detail=event.detail,
        fired_at=event.fired_at,
        notified_at=event.notified_at,
    )


@router.get(
    "/v1/alert-events",
    operation_id="listAlertEvents",
    summary="Recently fired alerts",
    response_model=AlertEventList,
)
async def list_alert_events(
    admin: AnyAdmin,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    rule_id: Annotated[str | None, Query(pattern=r"^alr_[0-9A-HJKMNP-TV-Z]{26}$")] = None,
) -> Any:
    rows = await AlertService(session).events(admin.tenant_id, limit, rule_id)
    return {"data": [event_out(e, n) for e, n in rows]}
