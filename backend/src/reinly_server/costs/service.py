"""Cost tracker service (15.1-15.7): ingestion, pricing, aggregations and budgets.

Nothing here is on the decision path: usage is reported after the fact, and a failure to
record or price usage never changes an action's outcome. The one control here, budget
auto-suspend, goes through the normal kill-switch path (agents service + kill switch
service), so a suspension by budget behaves exactly like one by an admin.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import Date, cast, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.audit.service import AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.errors import ConflictError, NotFoundError, ValidationFailedError
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.costs.models import AgentBudget, BudgetAlert, LlmUsage, ModelPrice
from reinly_server.costs.pricing import (
    STARTER_PRICES,
    STARTER_PRICES_AS_OF,
    cost_usd,
    find_price,
    normalise,
    usage_from_response,
)
from reinly_server.events.service import EventService

logger = logging.getLogger("reinly.costs")

MAX_FUTURE_SKEW = timedelta(minutes=10)
REPRICE_LIMIT = 50_000
BUDGET_ACTOR_SESSION = "system:budget"


@dataclass(frozen=True)
class UsageInput:
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    occurred_at: datetime
    action_id: str | None = None


@dataclass
class BudgetCheck:
    """New alerts raised by one check, and agents suspended because of them."""

    alerts: list[BudgetAlert] = field(default_factory=list)
    suspended: list[str] = field(default_factory=list)


def period_starts(now: datetime) -> tuple[datetime, datetime]:
    """Start of the current UTC day and month (budgets are in UTC; see 22-cost-tracker §4)."""
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day, day.replace(day=1)


class CostService(Service):
    def __init__(
        self, session: AsyncSession, redis: Redis | None = None, api_keys: Any = None
    ) -> None:
        super().__init__(session)
        self.redis = redis
        self.api_keys = api_keys  # needed only to auto-suspend (AgentService)
        self.audit = AuditService(session)
        self.events = EventService(session)

    # ================================================================ pricing (15.3)

    async def prices(self, tenant_id: str) -> Sequence[ModelPrice]:
        return (
            await self.session.scalars(
                select(ModelPrice)
                .where(ModelPrice.tenant_id == tenant_id)
                .order_by(ModelPrice.provider, ModelPrice.model, ModelPrice.effective_from.desc())
            )
        ).all()

    async def add_price(
        self,
        actor: AdminPrincipal,
        *,
        provider: str,
        model: str,
        input_per_mtok: Decimal,
        output_per_mtok: Decimal,
        effective_from: datetime | None = None,
        change_note: str | None = None,
    ) -> ModelPrice:
        provider, model = normalise(provider), normalise(model)
        if not provider or not model:
            raise ValidationFailedError("provider and model are required")
        when = (effective_from or datetime.now(UTC)).astimezone(UTC)
        exists = await self.session.scalar(
            select(ModelPrice.id).where(
                ModelPrice.tenant_id == actor.tenant_id,
                ModelPrice.provider == provider,
                ModelPrice.model == model,
                ModelPrice.effective_from == when,
            )
        )
        if exists:
            raise ConflictError(f"{provider}/{model} already has a price from {when.isoformat()}")
        price = ModelPrice(
            id=new_id("prc"),
            tenant_id=actor.tenant_id,
            provider=provider,
            model=model,
            input_per_mtok=input_per_mtok,
            output_per_mtok=output_per_mtok,
            effective_from=when,
            change_note=change_note,
            created_by=actor.user_id,
        )
        self.session.add(price)
        await self.session.flush()
        repriced = await self.reprice(actor.tenant_id, provider)
        await self.audit.record(
            tenant_id=actor.tenant_id,
            event_type="pricing.added",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="model_pricing",
            subject_id=price.id,
            data={
                "provider": provider,
                "model": model,
                "input_per_mtok": str(input_per_mtok),
                "output_per_mtok": str(output_per_mtok),
                "effective_from": when.isoformat(),
                "change_note": change_note,
                "repriced_records": repriced,
            },
        )
        return price

    async def add_starter_prices(self, actor: AdminPrincipal) -> list[ModelPrice]:
        """Add the built-in starter prices for models that have no price yet."""
        have = {(p.provider, p.model) for p in await self.prices(actor.tenant_id)}
        added = []
        for starter in STARTER_PRICES:
            if (starter.provider, starter.model) in have:
                continue
            added.append(
                await self.add_price(
                    actor,
                    provider=starter.provider,
                    model=starter.model,
                    input_per_mtok=starter.input_per_mtok,
                    output_per_mtok=starter.output_per_mtok,
                    effective_from=STARTER_PRICES_AS_OF,
                    change_note=f"Starter price as listed on {starter.source} on "
                    f"{STARTER_PRICES_AS_OF.date().isoformat()}. Check before relying on it.",
                )
            )
        return added

    async def reprice(self, tenant_id: str, provider: str) -> int:
        """Price usage rows of ``provider`` that had no price when they arrived."""
        rows = (
            await self.session.scalars(
                select(LlmUsage)
                .where(
                    LlmUsage.tenant_id == tenant_id,
                    LlmUsage.provider == provider,
                    LlmUsage.cost_usd.is_(None),
                )
                .limit(REPRICE_LIMIT)
            )
        ).all()
        if not rows:
            return 0
        prices = await self.prices(tenant_id)
        count = 0
        for row in rows:
            price = find_price(prices, row.provider, row.model, row.occurred_at)
            if price is not None:
                row.cost_usd = cost_usd(row.input_tokens, row.output_tokens, price)
                row.pricing_id = price.id
                count += 1
        return count

    # ================================================================ ingestion (15.2, 15.5)

    async def ingest(self, agent: Agent, records: Sequence[UsageInput]) -> list[LlmUsage]:
        """Store SDK-reported usage for ``agent``. All or nothing: one bad record fails all."""
        now = datetime.now(UTC)
        errors: list[dict[str, str]] = []
        action_ids = {r.action_id for r in records if r.action_id}
        owned: set[str] = set()
        if action_ids:
            owned = set(
                (
                    await self.session.scalars(
                        select(Action.id).where(
                            Action.id.in_(action_ids), Action.agent_id == agent.id
                        )
                    )
                ).all()
            )
        for i, r in enumerate(records):
            if r.occurred_at > now + MAX_FUTURE_SKEW:
                errors.append({"pointer": f"/records/{i}/occurred_at", "message": "in the future"})
            if r.action_id and r.action_id not in owned:
                errors.append(
                    {"pointer": f"/records/{i}/action_id", "message": "not an action of this agent"}
                )
        if errors:
            raise ValidationFailedError("usage records refused", errors=errors)
        prices = await self.prices(agent.tenant_id)
        rows = [self._row(agent, r, "sdk", prices) for r in records]
        self.session.add_all(rows)
        await self.session.flush()
        return rows

    async def record_gateway_call(
        self, action: Action, host: str, body: object, at: datetime
    ) -> LlmUsage | None:
        """Usage from a governed api_call's response (15.5). Best effort; never raises."""
        try:
            found = usage_from_response(host, body)
            if found is None:
                return None
            provider, model, inp, out = found
            agent = await self.session.get(Agent, action.agent_id)
            if agent is None:
                return None
            prices = await self.prices(action.tenant_id)
            row = self._row(
                agent, UsageInput(provider, model, inp, out, at, action.id), "gateway", prices
            )
            self.session.add(row)
            return row
        except Exception:  # cost tracking must never break an execution
            logger.warning("could not record gateway usage", exc_info=True)
            return None

    @staticmethod
    def _row(agent: Agent, r: UsageInput, source: str, prices: Sequence[ModelPrice]) -> LlmUsage:
        provider, model = normalise(r.provider)[:64], normalise(r.model)[:128]
        price = find_price(prices, provider, model, r.occurred_at)
        return LlmUsage(
            tenant_id=agent.tenant_id,
            agent_id=agent.id,
            action_id=r.action_id,
            source=source,
            provider=provider,
            model=model,
            input_tokens=r.input_tokens,
            output_tokens=r.output_tokens,
            cost_usd=cost_usd(r.input_tokens, r.output_tokens, price) if price else None,
            pricing_id=price.id if price else None,
            occurred_at=r.occurred_at,
        )

    # ================================================================ aggregations (15.6)

    async def summary(
        self, tenant_id: str, start: datetime, end: datetime, tz: str
    ) -> dict[str, Any]:
        window = (
            LlmUsage.tenant_id == tenant_id,
            LlmUsage.occurred_at >= start,
            LlmUsage.occurred_at < end,
        )
        cost = func.coalesce(func.sum(LlmUsage.cost_usd), 0)
        tokens_in = func.coalesce(func.sum(LlmUsage.input_tokens), 0)
        tokens_out = func.coalesce(func.sum(LlmUsage.output_tokens), 0)
        unpriced = func.count().filter(LlmUsage.cost_usd.is_(None))

        total = (
            await self.session.execute(
                select(cost, tokens_in, tokens_out, func.count(), unpriced).where(*window)
            )
        ).one()
        local_day = cast(func.timezone(literal(tz), LlmUsage.occurred_at), Date)
        days = (
            await self.session.execute(
                select(local_day, cost, tokens_in, tokens_out)
                .where(*window)
                .group_by(local_day)
                .order_by(local_day)
            )
        ).all()
        agents = (
            await self.session.execute(
                select(
                    LlmUsage.agent_id,
                    Agent.name,
                    cost,
                    tokens_in,
                    tokens_out,
                    func.count(),
                    unpriced,
                )
                .join(Agent, Agent.id == LlmUsage.agent_id)
                .where(*window)
                .group_by(LlmUsage.agent_id, Agent.name)
                .order_by(cost.desc(), Agent.name)
            )
        ).all()
        models = (
            await self.session.execute(
                select(
                    LlmUsage.provider,
                    LlmUsage.model,
                    cost,
                    tokens_in,
                    tokens_out,
                    func.count(),
                    unpriced,
                )
                .where(*window)
                .group_by(LlmUsage.provider, LlmUsage.model)
                .order_by(cost.desc(), LlmUsage.provider, LlmUsage.model)
            )
        ).all()
        return {
            "from": start,
            "to": end,
            "total_usd": Decimal(total[0]),
            "input_tokens": int(total[1]),
            "output_tokens": int(total[2]),
            "records": int(total[3]),
            "unpriced_records": int(total[4]),
            "by_day": [
                {"date": d, "cost_usd": Decimal(c), "input_tokens": int(i), "output_tokens": int(o)}
                for d, c, i, o in days
            ],
            "by_agent": [
                {
                    "agent_id": a,
                    "name": n,
                    "cost_usd": Decimal(c),
                    "input_tokens": int(i),
                    "output_tokens": int(o),
                    "records": int(r),
                    "unpriced_records": int(u),
                }
                for a, n, c, i, o, r, u in agents
            ],
            "by_model": [
                {
                    "provider": p,
                    "model": m,
                    "cost_usd": Decimal(c),
                    "input_tokens": int(i),
                    "output_tokens": int(o),
                    "records": int(r),
                    "unpriced_records": int(u),
                }
                for p, m, c, i, o, r, u in models
            ],
        }

    async def spent_since(self, agent_id: str, since: datetime) -> Decimal:
        value = await self.session.scalar(
            select(func.coalesce(func.sum(LlmUsage.cost_usd), 0)).where(
                LlmUsage.agent_id == agent_id, LlmUsage.occurred_at >= since
            )
        )
        return Decimal(value or 0)

    async def cost_since(self, tenant_id: str, since: datetime) -> Decimal | None:
        """Tenant cost since ``since`` (the overview card); None if nothing was reported."""
        total, count = (
            await self.session.execute(
                select(func.sum(LlmUsage.cost_usd), func.count()).where(
                    LlmUsage.tenant_id == tenant_id, LlmUsage.occurred_at >= since
                )
            )
        ).one()
        if not count:
            return None
        return Decimal(total or 0)

    async def export_rows(self, tenant_id: str, start: datetime, end: datetime) -> Any:
        return await self.session.stream(
            select(LlmUsage, Agent.name)
            .join(Agent, Agent.id == LlmUsage.agent_id)
            .where(
                LlmUsage.tenant_id == tenant_id,
                LlmUsage.occurred_at >= start,
                LlmUsage.occurred_at < end,
            )
            .order_by(LlmUsage.occurred_at, LlmUsage.id)
            .execution_options(yield_per=1000)
        )

    # ================================================================ budgets (15.7)

    async def budget(self, tenant_id: str, agent_id: str) -> AgentBudget | None:
        budget = await self.session.get(AgentBudget, agent_id)
        return budget if budget is not None and budget.tenant_id == tenant_id else None

    async def set_budget(
        self,
        actor: AdminPrincipal,
        agent: Agent,
        *,
        daily_usd: Decimal | None,
        monthly_usd: Decimal | None,
        alert_percent: int,
        auto_suspend: bool,
    ) -> AgentBudget:
        if daily_usd is None and monthly_usd is None:
            raise ValidationFailedError("set a daily or a monthly limit (or delete the budget)")
        values = {
            "tenant_id": agent.tenant_id,
            "daily_usd": daily_usd,
            "monthly_usd": monthly_usd,
            "alert_percent": alert_percent,
            "auto_suspend": auto_suspend,
            "updated_by": actor.user_id,
            "updated_at": datetime.now(UTC),
        }
        await self.session.execute(
            pg_insert(AgentBudget)
            .values(agent_id=agent.id, **values)
            .on_conflict_do_update(index_elements=[AgentBudget.agent_id], set_=values)
        )
        await self.audit.record(
            tenant_id=agent.tenant_id,
            event_type="budget.set",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
            data={
                "daily_usd": None if daily_usd is None else str(daily_usd),
                "monthly_usd": None if monthly_usd is None else str(monthly_usd),
                "alert_percent": alert_percent,
                "auto_suspend": auto_suspend,
            },
        )
        budget = await self.session.get(AgentBudget, agent.id, populate_existing=True)
        if budget is None:  # pragma: no cover - just upserted
            raise NotFoundError("budget not found")
        return budget

    async def delete_budget(self, actor: AdminPrincipal, agent: Agent) -> None:
        result = await self.session.execute(
            delete(AgentBudget).where(AgentBudget.agent_id == agent.id)
        )
        if not getattr(result, "rowcount", 0):
            raise NotFoundError("this agent has no budget")
        await self.audit.record(
            tenant_id=agent.tenant_id,
            event_type="budget.deleted",
            actor_type="user",
            actor_id=actor.user_id,
            subject_type="agent",
            subject_id=agent.id,
        )

    async def check_budget(self, agent_id: str, now: datetime | None = None) -> BudgetCheck:
        """Raise each alert once per period and level; auto-suspend when a limit is reached.

        The caller commits, then cancels in-flight work for ``result.suspended`` (as the
        suspend endpoint does).
        """
        from reinly_server.agents.service import AgentService
        from reinly_server.killswitch.service import KillSwitchService

        result = BudgetCheck()
        budget = await self.session.get(AgentBudget, agent_id)
        if budget is None:
            return result
        now = now or datetime.now(UTC)
        day, month = period_starts(now)
        exceeded_reasons = []
        for period, start, limit in (
            ("day", day, budget.daily_usd),
            ("month", month, budget.monthly_usd),
        ):
            if limit is None:
                continue
            spent = await self.spent_since(agent_id, start)
            levels = []
            if spent >= limit * Decimal(budget.alert_percent) / 100:
                levels.append("warning")
            if spent >= limit:
                levels.append("exceeded")
                exceeded_reasons.append(f"{period} budget ${limit} reached (${spent:.2f} spent)")
            for level in levels:
                alert = await self._raise_alert(budget, period, start.date(), level, spent, limit)
                if alert is not None:
                    result.alerts.append(alert)

        new_exceeded = any(a.level == "exceeded" for a in result.alerts)
        if budget.auto_suspend and new_exceeded:
            agent = await self.session.get(Agent, agent_id)
            if agent is not None and agent.status == "active":
                actor = AdminPrincipal(
                    user_id=budget.updated_by,
                    tenant_id=budget.tenant_id,
                    role="superadmin",
                    session_id=BUDGET_ACTOR_SESSION,
                )
                reason = "Automatic budget stop: " + "; ".join(exceeded_reasons)
                if self.api_keys is None:
                    raise RuntimeError("CostService needs api_keys to auto-suspend")
                agents = AgentService(self.session, self.api_keys)
                await agents.suspend(actor, agent_id, reason[:1000])
                await KillSwitchService(self.session, self.redis).after_suspend(
                    actor, agents.last_stopped, reason[:1000]
                )
                result.suspended = list(agents.last_stopped)
                for alert in result.alerts:
                    if alert.level == "exceeded":
                        alert.suspended = True
        for alert in result.alerts:
            await self.audit.record(
                tenant_id=budget.tenant_id,
                event_type="budget.alert",
                actor_type="system",
                actor_id="cost-tracker",
                subject_type="agent",
                subject_id=agent_id,
                data=_alert_data(alert),
            )
            await self.events.emit(
                tenant_id=budget.tenant_id,
                event_type="budget.alert",
                data={"agent_id": agent_id, **_alert_data(alert)},
            )
        return result

    async def _raise_alert(
        self,
        budget: AgentBudget,
        period: str,
        period_start: date,
        level: str,
        spent: Decimal,
        limit: Decimal,
    ) -> BudgetAlert | None:
        alert_id = await self.session.scalar(
            pg_insert(BudgetAlert)
            .values(
                tenant_id=budget.tenant_id,
                agent_id=budget.agent_id,
                period=period,
                period_start=period_start,
                level=level,
                spent_usd=spent,
                limit_usd=limit,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    BudgetAlert.agent_id, BudgetAlert.period, BudgetAlert.period_start,
                    BudgetAlert.level,
                ]
            )
            .returning(BudgetAlert.id)
        )  # fmt: skip
        if alert_id is None:
            return None  # already raised for this period and level
        return await self.session.get(BudgetAlert, alert_id)

    async def budgets_with_recent_usage(self, since: datetime) -> list[str]:
        """Agents that have a budget and reported usage since ``since`` (for the sweep)."""
        return list(
            (
                await self.session.scalars(
                    select(AgentBudget.agent_id)
                    .where(
                        AgentBudget.agent_id.in_(
                            select(LlmUsage.agent_id).where(LlmUsage.received_at >= since)
                        )
                    )
                    .order_by(AgentBudget.agent_id)
                )
            ).all()
        )

    async def mark_notified(self, alert_ids: list[int]) -> None:
        await self.session.execute(
            update(BudgetAlert)
            .where(BudgetAlert.id.in_(alert_ids))
            .values(notified_at=datetime.now(UTC))
        )


def _alert_data(alert: BudgetAlert) -> dict[str, Any]:
    return {
        "period": alert.period,
        "period_start": alert.period_start.isoformat(),
        "level": alert.level,
        "spent_usd": str(alert.spent_usd),
        "limit_usd": str(alert.limit_usd),
        "suspended": bool(alert.suspended),
    }
