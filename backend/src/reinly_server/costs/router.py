"""Cost tracker API (15.2, 15.3, 15.6, 15.7, 15.10). See docs/architecture/22-cost-tracker.md."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from reinly_server.agents.router import AgentIdPath, Agents
from reinly_server.auth.deps import ProposingAgent, require_roles
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.container import Container
from reinly_server.core.deps import ContainerDep, SessionDep
from reinly_server.core.errors import (
    GovernanceUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from reinly_server.costs.models import AgentBudget, ModelPrice
from reinly_server.costs.pricing import STARTER_PRICES_AS_OF
from reinly_server.costs.service import CostService, UsageInput, period_starts
from reinly_server.tokens.client import cancel_in_flight

router = APIRouter(tags=["usage"])

AnyAdmin = Annotated[AdminPrincipal, require_roles("superadmin", "approver", "auditor")]
SuperAdmin = Annotated[AdminPrincipal, require_roles("superadmin")]
Exporter = Annotated[AdminPrincipal, require_roles("superadmin", "auditor")]
MAX_RANGE = timedelta(days=366)
Money = Annotated[Decimal, Field(ge=0, le=Decimal("999999"), decimal_places=6)]  # numeric(12,6)


def cost_service(session: SessionDep, container: ContainerDep) -> CostService:
    return CostService(session, container.redis, container.security.api_keys)


Costs = Annotated[CostService, Depends(cost_service)]


async def cancel_suspended(container: Container, tenant_id: str, agent_ids: list[str]) -> None:
    runner = container.gateway_runner()
    if runner is not None and agent_ids:
        await cancel_in_flight(runner, tenant_id, agent_ids)


# ------------------------------------------------------------------ usage (15.2)


class UsageRecordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    input_tokens: int = Field(ge=0, le=100_000_000)
    output_tokens: int = Field(ge=0, le=100_000_000)
    action_id: str | None = Field(default=None, pattern=r"^act_[0-9A-HJKMNP-TV-Z]{26}$")
    occurred_at: datetime


class UsageReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    records: list[UsageRecordIn] = Field(min_length=1, max_length=500)


class UsageAccepted(BaseModel):
    accepted: int
    unpriced: int


@router.post(
    "/v1/usage",
    operation_id="reportUsage",
    summary="Report LLM token usage",
    status_code=202,
    response_model=UsageAccepted,
)
async def report_usage(
    caller: ProposingAgent, body: UsageReport, service: Costs, container: ContainerDep
) -> UsageAccepted:
    _, agent = caller
    rows = await service.ingest(
        agent,
        [
            UsageInput(
                r.provider, r.model, r.input_tokens, r.output_tokens,
                r.occurred_at if r.occurred_at.tzinfo else r.occurred_at.replace(tzinfo=UTC),
                r.action_id,
            )
            for r in body.records
        ],
    )  # fmt: skip
    check = await service.check_budget(agent.id)
    await service.session.commit()
    await cancel_suspended(container, agent.tenant_id, check.suspended)
    return UsageAccepted(accepted=len(rows), unpriced=sum(1 for r in rows if r.cost_usd is None))


# ------------------------------------------------------------------ pricing (15.3)


class PriceOut(BaseModel):
    pricing_id: str
    provider: str
    model: str
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    effective_from: datetime
    change_note: str | None
    created_by: str | None
    created_at: datetime
    current: bool

    @classmethod
    def of(cls, p: ModelPrice, current: bool) -> PriceOut:
        return cls(
            pricing_id=p.id, provider=p.provider, model=p.model,
            input_per_mtok=p.input_per_mtok, output_per_mtok=p.output_per_mtok,
            effective_from=p.effective_from, change_note=p.change_note,
            created_by=p.created_by, created_at=p.created_at, current=current,
        )  # fmt: skip


class PriceList(BaseModel):
    items: list[PriceOut]
    starter_prices_as_of: date


class PriceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    model: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@/-]*$")
    input_per_mtok: Money
    output_per_mtok: Money
    effective_from: datetime | None = None
    change_note: str | None = Field(default=None, max_length=1000)


def _price_list(prices: list[ModelPrice]) -> PriceList:
    now = datetime.now(UTC)
    current: dict[tuple[str, str], str] = {}
    for p in prices:  # newest first within each provider/model
        if p.effective_from <= now:
            current.setdefault((p.provider, p.model), p.id)
    return PriceList(
        items=[PriceOut.of(p, current.get((p.provider, p.model)) == p.id) for p in prices],
        starter_prices_as_of=STARTER_PRICES_AS_OF.date(),
    )


@router.get("/v1/costs/pricing", operation_id="listModelPricing", response_model=PriceList)
async def list_pricing(admin: AnyAdmin, service: Costs) -> PriceList:
    return _price_list(list(await service.prices(admin.tenant_id)))


@router.post(
    "/v1/costs/pricing",
    operation_id="addModelPrice",
    status_code=201,
    response_model=PriceOut,
)
async def add_price(admin: SuperAdmin, body: PriceIn, service: Costs) -> PriceOut:
    if body.effective_from is not None and body.effective_from.tzinfo is None:
        raise ValidationFailedError("effective_from needs a time zone")
    price = await service.add_price(
        admin,
        provider=body.provider,
        model=body.model,
        input_per_mtok=body.input_per_mtok,
        output_per_mtok=body.output_per_mtok,
        effective_from=body.effective_from,
        change_note=body.change_note,
    )
    return PriceOut.of(price, price.effective_from <= datetime.now(UTC))


@router.post(
    "/v1/costs/pricing/starter",
    operation_id="addStarterPrices",
    response_model=PriceList,
)
async def add_starter(admin: SuperAdmin, service: Costs) -> PriceList:
    await service.add_starter_prices(admin)
    return _price_list(list(await service.prices(admin.tenant_id)))


# ------------------------------------------------------------------ summary, export (15.6, 15.10)


def _window(start: date | None, end: date | None, tz: str | None) -> tuple[datetime, datetime, str]:
    try:
        zone = ZoneInfo(tz) if tz else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailedError(f"unknown time zone: {tz}") from exc
    today = datetime.now(zone).date()
    last = end or today
    first = start or (last - timedelta(days=29))
    if first > last:
        raise ValidationFailedError("from must not be after to")
    lo = datetime.combine(first, time.min, tzinfo=zone)
    hi = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone)
    if hi - lo > MAX_RANGE:
        raise ValidationFailedError("the range can be at most 366 days")
    return lo, hi, zone.key


class DayCost(BaseModel):
    date: date
    cost_usd: Decimal
    input_tokens: int
    output_tokens: int


class AgentCost(BaseModel):
    agent_id: str
    name: str
    cost_usd: Decimal
    input_tokens: int
    output_tokens: int
    records: int
    unpriced_records: int


class ModelCost(BaseModel):
    provider: str
    model: str
    cost_usd: Decimal
    input_tokens: int
    output_tokens: int
    records: int
    unpriced_records: int


class CostSummary(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: datetime = Field(alias="from")
    to: datetime
    time_zone: str
    total_usd: Decimal
    input_tokens: int
    output_tokens: int
    records: int
    unpriced_records: int
    by_day: list[DayCost]
    by_agent: list[AgentCost]
    by_model: list[ModelCost]


@router.get(
    "/v1/costs/summary",
    operation_id="getCostSummary",
    response_model=CostSummary,
    response_model_by_alias=True,
)
async def summary(
    admin: AnyAdmin,
    service: Costs,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    tz: Annotated[str | None, Query(max_length=64)] = None,
) -> CostSummary:
    lo, hi, zone = _window(start, end, tz)
    data: dict[str, Any] = await service.summary(admin.tenant_id, lo, hi, zone)
    data["from_"] = data.pop("from")
    return CostSummary(time_zone=zone, **data)


EXPORT_COLUMNS = (
    "occurred_at", "agent_id", "agent_name", "action_id", "source", "provider", "model",
    "input_tokens", "output_tokens", "cost_usd", "pricing_id",
)  # fmt: skip


def _csv_cell(value: object) -> str:
    """Neutralise spreadsheet formulas in exported text (CSV injection)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


async def _csv_lines(rows: Any) -> AsyncIterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    async for usage, name in rows:
        writer.writerow(
            [
                usage.occurred_at.isoformat(), usage.agent_id, _csv_cell(name),
                usage.action_id or "", usage.source, _csv_cell(usage.provider),
                _csv_cell(usage.model), usage.input_tokens, usage.output_tokens,
                "" if usage.cost_usd is None else str(usage.cost_usd), usage.pricing_id or "",
            ]
        )  # fmt: skip
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
    if buffer.getvalue():
        yield buffer.getvalue()


@router.get("/v1/costs/export", operation_id="exportCosts", response_class=StreamingResponse)
async def export(
    admin: Exporter,
    container: ContainerDep,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    tz: Annotated[str | None, Query(max_length=64)] = None,
) -> StreamingResponse:
    lo, hi, _ = _window(start, end, tz)
    factory = container.session_factory
    if factory is None:
        raise GovernanceUnavailableError("database not configured")

    async def lines() -> AsyncIterator[str]:
        # Its own session: the request's session is committed and closed before the
        # response (and so the stream) starts (core/deps.py).
        async with factory() as stream_session:
            rows = await cost_service(stream_session, container).export_rows(
                admin.tenant_id, lo, hi
            )
            async for chunk in _csv_lines(rows):
                yield chunk

    filename = f"reinly-costs-{lo.date().isoformat()}-to-{(hi - timedelta(days=1)).date()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------ budgets (15.7)


class BudgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_usd: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"), decimal_places=2)
    monthly_usd: Decimal | None = Field(
        default=None, gt=0, le=Decimal("10000000"), decimal_places=2
    )
    alert_percent: int = Field(default=80, ge=1, le=100)
    auto_suspend: bool = False


class BudgetOut(BaseModel):
    agent_id: str
    daily_usd: Decimal | None
    monthly_usd: Decimal | None
    alert_percent: int
    auto_suspend: bool
    updated_by: str
    updated_at: datetime
    spent_today_usd: Decimal
    spent_this_month_usd: Decimal


async def _budget_out(service: CostService, budget: AgentBudget) -> BudgetOut:
    day, month = period_starts(datetime.now(UTC))
    return BudgetOut(
        agent_id=budget.agent_id, daily_usd=budget.daily_usd, monthly_usd=budget.monthly_usd,
        alert_percent=budget.alert_percent, auto_suspend=budget.auto_suspend,
        updated_by=budget.updated_by, updated_at=budget.updated_at,
        spent_today_usd=await service.spent_since(budget.agent_id, day),
        spent_this_month_usd=await service.spent_since(budget.agent_id, month),
    )  # fmt: skip


@router.get("/v1/agents/{agent_id}/budget", operation_id="getAgentBudget", response_model=BudgetOut)
async def get_budget(
    admin: AnyAdmin, agent_id: AgentIdPath, agents: Agents, service: Costs
) -> BudgetOut:
    await agents.get(admin.tenant_id, agent_id)
    budget = await service.budget(admin.tenant_id, agent_id)
    if budget is None:
        raise NotFoundError("this agent has no budget")
    return await _budget_out(service, budget)


@router.put("/v1/agents/{agent_id}/budget", operation_id="setAgentBudget", response_model=BudgetOut)
async def set_budget(
    admin: SuperAdmin,
    agent_id: AgentIdPath,
    body: BudgetIn,
    agents: Agents,
    service: Costs,
    container: ContainerDep,
) -> BudgetOut:
    agent = await agents.get(admin.tenant_id, agent_id)
    budget = await service.set_budget(
        admin,
        agent,
        daily_usd=body.daily_usd,
        monthly_usd=body.monthly_usd,
        alert_percent=body.alert_percent,
        auto_suspend=body.auto_suspend,
    )
    check = await service.check_budget(agent.id)  # a lower limit may already be reached
    out = await _budget_out(service, budget)
    await service.session.commit()
    await cancel_suspended(container, admin.tenant_id, check.suspended)
    return out


@router.delete("/v1/agents/{agent_id}/budget", operation_id="deleteAgentBudget", status_code=204)
async def delete_budget(
    admin: SuperAdmin, agent_id: AgentIdPath, agents: Agents, service: Costs
) -> Response:
    agent = await agents.get(admin.tenant_id, agent_id)
    await service.delete_budget(admin, agent)
    return Response(status_code=204)
