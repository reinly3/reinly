"""Analytics queries (16.1-16.4, 16.7-16.10). Read-only; nothing here is on the decision path.

Day boundaries are UTC. Risk over time reads the ``analytics_risk_daily`` materialized view for
days before today and live decisions for today, so a request never scans more than one day of
raw decisions for the chart. Everything else is a bounded live query over indexed columns.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import Date, Float, and_, case, cast, column, func, literal_column, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.analytics.models import AnalyticsRefresh, risk_daily
from reinly_server.approvals.models import Approval, ApprovalDecision
from reinly_server.auth.models import User
from reinly_server.core.repository import Service
from reinly_server.decision.models import DecisionRecord

CATEGORIES = ("LOW", "MEDIUM", "HIGH", "PROHIBITED")
RISKY = ("HIGH", "PROHIBITED")
T = TypeVar("T")


# ------------------------------------------------------------------ small TTL cache (16.10)


class TtlCache:
    """Per-process cache for analytics answers. Short TTL: numbers may lag by that much."""

    def __init__(self, ttl_s: float = 30.0, size: int = 256) -> None:
        self.ttl_s, self.size = ttl_s, size
        self._items: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()

    async def get(self, key: tuple[Any, ...], compute: Callable[[], Awaitable[T]]) -> T:
        now = time.monotonic()
        hit = self._items.get(key)
        if hit is not None and hit[0] > now:
            self._items.move_to_end(key)
            return hit[1]  # type: ignore[no-any-return]
        value = await compute()
        self._items[key] = (now + self.ttl_s, value)
        self._items.move_to_end(key)
        while len(self._items) > self.size:
            self._items.popitem(last=False)
        return value

    def clear(self) -> None:
        self._items.clear()


cache = TtlCache()


def utc_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


@dataclass(frozen=True)
class Window:
    """Whole UTC days, ``first`` to ``last`` inclusive."""

    first: date
    last: date

    @property
    def start(self) -> datetime:
        return utc_start(self.first)

    @property
    def end(self) -> datetime:
        return utc_start(self.last + timedelta(days=1))


def _counts() -> dict[str, int]:
    return dict.fromkeys(CATEGORIES, 0)


class AnalyticsService(Service):
    # ============================================================== 16.1 risk over time

    async def refreshed_at(self, name: str = "risk_daily") -> datetime | None:
        row = await self.session.get(AnalyticsRefresh, name)
        return row.refreshed_at if row else None

    async def risk_over_time(
        self, tenant_id: str, window: Window, agent_id: str | None = None, live: bool = False
    ) -> dict[str, Any]:
        """``live=True`` counts every day from raw decisions (reports: exact, short ranges)."""
        today = datetime.now(UTC).date()
        live_from = window.first if live else max(window.first, today)
        rows: list[tuple[date, str, str, int, int, int]] = []
        # Complete days from the rollup...
        if live_from > window.first:
            mv = risk_daily.c
            q = select(
                mv.day, mv.agent_id, mv.category, mv.actions, mv.score_sum, mv.score_max
            ).where(
                mv.tenant_id == tenant_id,
                mv.day >= window.first,
                mv.day < live_from,
            )
            if agent_id:
                q = q.where(mv.agent_id == agent_id)
            rows += [
                (d, a, c, int(n), int(s), int(m))
                for d, a, c, n, s, m in (await self.session.execute(q)).all()
            ]
        # ...and today live (the rollup is refreshed every few minutes, so it may lag today).
        if window.last >= live_from:
            day_col = cast(func.timezone("UTC", DecisionRecord.decided_at), Date)
            q2 = (
                select(
                    day_col,
                    Action.agent_id,
                    DecisionRecord.category,
                    func.count(),
                    func.sum(DecisionRecord.risk_score),
                    func.max(DecisionRecord.risk_score),
                )
                .join(Action, Action.id == DecisionRecord.action_id)
                .where(
                    DecisionRecord.tenant_id == tenant_id,
                    DecisionRecord.decided_at >= utc_start(live_from),
                    DecisionRecord.decided_at < window.end,
                )
                .group_by(day_col, Action.agent_id, DecisionRecord.category)
            )
            if agent_id:
                q2 = q2.where(Action.agent_id == agent_id)
            rows += [
                (d, a, str(c), int(n), int(s or 0), int(m or 0))
                for d, a, c, n, s, m in (await self.session.execute(q2)).all()
            ]

        days: dict[date, dict[str, Any]] = {}
        agents: dict[str, dict[str, Any]] = {}
        for d, a, c, n, s, m in rows:
            day = days.setdefault(d, {"date": d, **_counts(), "score_sum": 0, "actions": 0})
            day[c] += n
            day["score_sum"] += s
            day["actions"] += n
            ag = agents.setdefault(
                a, {"agent_id": a, **_counts(), "score_sum": 0, "actions": 0, "max_score": 0}
            )
            ag[c] += n
            ag["score_sum"] += s
            ag["actions"] += n
            ag["max_score"] = max(ag["max_score"], m)
        names = await self._agent_names(list(agents))
        out_days = []
        cursor = window.first
        while cursor <= window.last:
            day = days.get(cursor, {"date": cursor, **_counts(), "score_sum": 0, "actions": 0})
            out_days.append(_with_avg(day))
            cursor += timedelta(days=1)
        out_agents = sorted(
            (
                _with_avg({**a, "name": names.get(a["agent_id"], a["agent_id"])})
                for a in agents.values()
            ),
            key=lambda a: (-(a["HIGH"] + a["PROHIBITED"]), -a["actions"], a["name"]),
        )
        return {
            "from": window.first,
            "to": window.last,
            "rollup_refreshed_at": await self.refreshed_at(),
            "days": out_days,
            "agents": out_agents,
        }

    async def _agent_names(self, ids: Sequence[str]) -> dict[str, str]:
        if not ids:
            return {}
        rows = await self.session.execute(select(Agent.id, Agent.name).where(Agent.id.in_(ids)))
        return {str(i): str(n) for i, n in rows.all()}

    # ============================================================== 16.2 top risky agents/targets

    async def top_risks(self, tenant_id: str, window: Window, limit: int) -> dict[str, Any]:
        risky = func.count().filter(DecisionRecord.category.in_(RISKY))
        base = (
            DecisionRecord.tenant_id == tenant_id,
            DecisionRecord.decided_at >= window.start,
            DecisionRecord.decided_at < window.end,
        )
        high = func.count().filter(DecisionRecord.category == "HIGH")
        prohibited = func.count().filter(DecisionRecord.category == "PROHIBITED")
        avg = func.avg(DecisionRecord.risk_score)
        agents = (
            await self.session.execute(
                select(
                    Action.agent_id,
                    Agent.name,
                    func.count(),
                    high,
                    prohibited,
                    avg,
                    func.max(DecisionRecord.risk_score),
                )
                .join(Action, Action.id == DecisionRecord.action_id)
                .join(Agent, Agent.id == Action.agent_id)
                .where(*base)
                .group_by(Action.agent_id, Agent.name)
                .having(risky > 0)
                .order_by(risky.desc(), avg.desc(), Agent.name)
                .limit(limit)
            )
        ).all()
        targets = (
            await self.session.execute(
                select(
                    Action.resource,
                    func.count(),
                    high,
                    prohibited,
                    avg,
                    func.count(func.distinct(Action.agent_id)),
                )
                .join(Action, Action.id == DecisionRecord.action_id)
                .where(*base)
                .group_by(Action.resource)
                .having(risky > 0)
                .order_by(risky.desc(), avg.desc(), Action.resource)
                .limit(limit)
            )
        ).all()
        return {
            "agents": [
                {
                    "agent_id": a,
                    "name": n,
                    "actions": int(c),
                    "high": int(h),
                    "prohibited": int(p),
                    "avg_score": round(float(s or 0), 1),
                    "max_score": int(m or 0),
                }
                for a, n, c, h, p, s, m in agents
            ],
            "targets": [
                {
                    "resource": r,
                    "actions": int(c),
                    "high": int(h),
                    "prohibited": int(p),
                    "avg_score": round(float(s or 0), 1),
                    "agents": int(g),
                }
                for r, c, h, p, s, g in targets
            ],
        }

    # ============================================================== 16.3 blocked and flagged

    async def blocked_summary(self, tenant_id: str, window: Window) -> dict[str, Any]:
        where = (
            Action.tenant_id == tenant_id,
            Action.received_at >= window.start,
            Action.received_at < window.end,
        )
        by_reason = (
            await self.session.execute(
                select(Action.reason_code, func.count())
                .where(*where, Action.status == "blocked")
                .group_by(Action.reason_code)
                .order_by(func.count().desc())
            )
        ).all()
        rule = (
            func.jsonb_array_elements(DecisionRecord.matched_rules)
            .table_valued(column("value", JSONB))
            .alias("m")
        )
        by_rule = (
            await self.session.execute(
                select(
                    rule.c.value["policy"].astext.label("policy"),
                    rule.c.value["rule_id"].astext.label("rule_id"),
                    func.count(),
                )
                .select_from(Action)
                .join(DecisionRecord, DecisionRecord.action_id == Action.id)
                .join(rule, literal_column("true"))
                .where(
                    *where,
                    Action.status == "blocked",
                    rule.c.value["effect"].astext == "deny",
                    rule.c.value["enforcement"].astext == "enforce",
                )
                .group_by(literal_column("policy"), literal_column("rule_id"))
                .order_by(func.count().desc())
                .limit(20)
            )
        ).all()
        flagged = (
            await self.session.execute(
                select(Approval.status, func.count())
                .where(
                    Approval.tenant_id == tenant_id,
                    Approval.flagged.is_(True),
                    Approval.created_at >= window.start,
                    Approval.created_at < window.end,
                )
                .group_by(Approval.status)
            )
        ).all()
        by_agent = (
            await self.session.execute(
                select(Action.agent_id, Agent.name, func.count())
                .join(Agent, Agent.id == Action.agent_id)
                .where(*where, Action.status == "blocked")
                .group_by(Action.agent_id, Agent.name)
                .order_by(func.count().desc(), Agent.name)
                .limit(20)
            )
        ).all()
        return {
            "blocked": sum(int(n) for _, n in by_reason),
            "by_reason": [{"reason_code": r, "count": int(n)} for r, n in by_reason],
            "by_rule": [{"policy": p, "rule_id": r, "count": int(n)} for p, r, n in by_rule],
            "by_agent": [{"agent_id": a, "name": n, "count": int(c)} for a, n, c in by_agent],
            "flagged_approvals": {str(s): int(n) for s, n in flagged},
        }

    # ============================================================== 16.4 anomalies

    async def anomalies(
        self,
        tenant_id: str,
        now: datetime | None = None,
        window_minutes: int = 60,
        baseline_days: int = 7,
    ) -> list[dict[str, Any]]:
        """Agents whose rate or average risk in the last window is far above their own baseline.

        Rate: the window's count against the agent's mean per window over the baseline. A spike
        needs at least 10 actions, 3x the mean and mean + 4 standard deviations (Poisson).
        Risk: average score at least 20 points above the baseline average, with at least 5
        actions in the window and 20 in the baseline. Agents with no baseline only flag at 30+
        actions in the window (a brand-new agent is not an anomaly by itself).
        """
        now = now or datetime.now(UTC)
        start = now - timedelta(minutes=window_minutes)
        base_start = start - timedelta(days=baseline_days)
        windows = baseline_days * 24 * 60 / window_minutes
        cur = func.count().filter(DecisionRecord.decided_at >= start)
        cur_avg = func.avg(case((DecisionRecord.decided_at >= start, DecisionRecord.risk_score)))
        base = func.count().filter(DecisionRecord.decided_at < start)
        base_avg = func.avg(case((DecisionRecord.decided_at < start, DecisionRecord.risk_score)))
        rows = (
            await self.session.execute(
                select(
                    Action.agent_id,
                    Agent.name,
                    cur,
                    cast(cur_avg, Float),
                    base,
                    cast(base_avg, Float),
                )
                .join(Action, Action.id == DecisionRecord.action_id)
                .join(Agent, Agent.id == Action.agent_id)
                .where(
                    DecisionRecord.tenant_id == tenant_id,
                    DecisionRecord.decided_at >= base_start,
                    DecisionRecord.decided_at < now,
                )
                .group_by(Action.agent_id, Agent.name)
                .having(cur > 0)
            )
        ).all()
        found = []
        for agent_id, name, c, c_avg, b, b_avg in rows:
            c, b = int(c), int(b)
            mean = b / windows
            if b == 0:
                if c >= 30:
                    found.append(
                        _anomaly(agent_id, name, "rate", c, 0.0, "no history, unusually busy")
                    )
            elif c >= max(10.0, 3 * mean, mean + 4 * math.sqrt(mean)):
                found.append(
                    _anomaly(
                        agent_id,
                        name,
                        "rate",
                        c,
                        round(mean, 2),
                        f"{c} actions in {window_minutes} min, usually {mean:.1f}",
                    )
                )
            if (
                c >= 5
                and b >= 20
                and c_avg is not None
                and b_avg is not None
                and c_avg - b_avg >= 20
            ):
                found.append(
                    _anomaly(
                        agent_id,
                        name,
                        "risk",
                        round(c_avg, 1),
                        round(b_avg, 1),
                        f"average risk {c_avg:.0f}, usually {b_avg:.0f}",
                    )
                )
        return sorted(found, key=lambda x: (x["kind"], x["name"]))

    # ============================================================== 16.7 approvals

    async def approval_stats(self, tenant_id: str, window: Window) -> dict[str, Any]:
        where = (
            Approval.tenant_id == tenant_id,
            Approval.created_at >= window.start,
            Approval.created_at < window.end,
        )
        statuses = {
            str(s): int(n)
            for s, n in (
                await self.session.execute(
                    select(Approval.status, func.count()).where(*where).group_by(Approval.status)
                )
            ).all()
        }
        minutes = func.extract("epoch", Approval.decided_at - Approval.created_at) / 60
        decided = Approval.status.in_(("approved", "consumed", "rejected"))
        p50, p90, mean = (
            await self.session.execute(
                select(
                    func.percentile_cont(0.5).within_group(minutes),
                    func.percentile_cont(0.9).within_group(minutes),
                    func.avg(minutes),
                ).where(*where, decided, Approval.decided_at.is_not(None))
            )
        ).one()
        by_category = (
            await self.session.execute(
                select(DecisionRecord.category, Approval.flagged, Approval.status, func.count())
                .join(DecisionRecord, DecisionRecord.id == Approval.decision_id)
                .where(*where)
                .group_by(DecisionRecord.category, Approval.flagged, Approval.status)
            )
        ).all()
        vote_minutes = func.extract("epoch", ApprovalDecision.decided_at - Approval.created_at) / 60
        by_approver = (
            await self.session.execute(
                select(
                    ApprovalDecision.user_id,
                    User.display_name,
                    func.count().filter(ApprovalDecision.vote == "approve"),
                    func.count().filter(ApprovalDecision.vote == "reject"),
                    func.percentile_cont(0.5).within_group(vote_minutes),
                )
                .join(Approval, Approval.id == ApprovalDecision.approval_id)
                .join(User, User.id == ApprovalDecision.user_id)
                .where(*where)
                .group_by(ApprovalDecision.user_id, User.display_name)
                .order_by(func.count().desc())
            )
        ).all()
        approved = statuses.get("approved", 0) + statuses.get("consumed", 0)
        rejected = statuses.get("rejected", 0)
        total = sum(statuses.values())
        cats: dict[tuple[str, bool], dict[str, int]] = {}
        for c, f, s, n in by_category:
            entry = cats.setdefault(
                (str(c), bool(f)), {"approved": 0, "rejected": 0, "expired": 0, "other": 0}
            )
            key = (
                "approved"
                if s in ("approved", "consumed")
                else s
                if s in ("rejected", "expired")
                else "other"
            )
            entry[key] += int(n)
        return {
            "total": total,
            "approved": approved,
            "rejected": rejected,
            "expired": statuses.get("expired", 0),
            "cancelled": statuses.get("cancelled", 0),
            "pending": statuses.get("pending", 0),
            "approve_rate": round(approved / (approved + rejected), 4)
            if approved + rejected
            else None,
            "response_minutes": {
                "p50": _round(p50),
                "p90": _round(p90),
                "mean": _round(mean),
            },
            "by_category": [
                {"category": c, "flagged": f, **v} for (c, f), v in sorted(cats.items())
            ],
            "by_approver": [
                {
                    "user_id": u,
                    "name": n,
                    "approved": int(a),
                    "rejected": int(r),
                    "median_minutes": _round(m),
                }
                for u, n, a, r, m in by_approver
            ],
        }

    # ============================================================== 16.8 policy effectiveness

    async def policy_effectiveness(self, tenant_id: str, window: Window) -> dict[str, Any]:
        from reinly_server.policies.service import PolicyService

        m = (
            func.jsonb_array_elements(DecisionRecord.matched_rules)
            .table_valued(column("value", JSONB))
            .alias("m")
        )
        policy = m.c.value["policy"].astext.label("policy")
        rule_id = m.c.value["rule_id"].astext.label("rule_id")
        effect = m.c.value["effect"].astext.label("effect")
        enforcement = m.c.value["enforcement"].astext.label("enforcement")
        rows = (
            await self.session.execute(
                select(
                    policy,
                    rule_id,
                    effect,
                    enforcement,
                    func.count(),
                    func.max(DecisionRecord.decided_at),
                )
                .select_from(DecisionRecord)
                .join(m, literal_column("true"))
                .where(
                    DecisionRecord.tenant_id == tenant_id,
                    DecisionRecord.decided_at >= window.start,
                    DecisionRecord.decided_at < window.end,
                )
                .group_by(policy, rule_id, effect, enforcement)
                .order_by(func.count().desc(), policy, rule_id)
            )
        ).all()
        hit = {(str(p), str(r)) for p, r, *_ in rows}
        decisions = await self.session.scalar(
            select(func.count()).where(
                DecisionRecord.tenant_id == tenant_id,
                DecisionRecord.decided_at >= window.start,
                DecisionRecord.decided_at < window.end,
            )
        )
        service = PolicyService(self.session)
        never = []
        for doc, version in await service.members(await service.current_set(tenant_id)):
            if doc.kind != "Policy":
                continue
            content = version.content if isinstance(version.content, dict) else {}
            spec = content.get("spec") or {}
            for rule in spec.get("rules") or []:
                rid = str(rule.get("id", ""))
                if rid and (doc.name, rid) not in hit:
                    never.append(
                        {
                            "policy": doc.name,
                            "rule_id": rid,
                            "effect": rule.get("effect"),
                            "enforcement": spec.get("enforcement", "enforce"),
                        }
                    )
        return {
            "decisions": int(decisions or 0),
            "rules": [
                {
                    "policy": p,
                    "rule_id": r,
                    "effect": e,
                    "enforcement": f,
                    "matches": int(n),
                    "last_matched_at": last,
                }
                for p, r, e, f, n, last in rows
            ],
            "never_triggered": never,
        }

    # ============================================================== 16.9 risk tuning

    async def risk_tuning(self, tenant_id: str, window: Window) -> dict[str, Any]:
        """Suggestions only; never applied. Evidence is what humans decided on approvals.

        * A risk rule whose actions were approved >= 95 % of the time (n >= 20) is a candidate
          for fewer points: people keep saying yes.
        * A risk rule whose actions were rejected >= 50 % of the time (n >= 10) may deserve more.
        * A rule that never fired across >= 200 decisions is listed (it may be dead weight or a
          typo in its feature).
        * MEDIUM approvals approved >= 98 % (n >= 50) suggest raising the MEDIUM threshold or
          adding an allow rule for the common case.
        """
        from reinly_server.risk.service import RiskService

        rid = func.jsonb_path_query(
            DecisionRecord.risk_explanation, text("'$.groups[*].rules[*].id'")
        ).label("rid")
        approved = func.count().filter(Approval.status.in_(("approved", "consumed")))
        rejected = func.count().filter(Approval.status == "rejected")
        window_where = and_(
            DecisionRecord.tenant_id == tenant_id,
            DecisionRecord.decided_at >= window.start,
            DecisionRecord.decided_at < window.end,
        )
        sub = (
            select(rid, Approval.status.label("status"))
            .select_from(DecisionRecord)
            .join(Approval, Approval.decision_id == DecisionRecord.id)
            .where(window_where)
            .subquery()
        )
        per_rule = (
            await self.session.execute(
                select(
                    sub.c.rid,
                    func.count().filter(sub.c.status.in_(("approved", "consumed"))),
                    func.count().filter(sub.c.status == "rejected"),
                ).group_by(sub.c.rid)
            )
        ).all()
        fired_sub = select(rid).select_from(DecisionRecord).where(window_where).subquery()
        fired = {
            str(r).strip('"')
            for (r,) in (await self.session.execute(select(fired_sub.c.rid).distinct())).all()
        }
        total = int(
            await self.session.scalar(
                select(func.count()).select_from(DecisionRecord).where(window_where)
            )
            or 0
        )
        medium = (
            await self.session.execute(
                select(approved, rejected)
                .select_from(Approval)
                .join(DecisionRecord, DecisionRecord.id == Approval.decision_id)
                .where(
                    window_where, DecisionRecord.category == "MEDIUM", Approval.flagged.is_(False)
                )
            )
        ).one()
        suggestions: list[dict[str, Any]] = []
        for raw, a, r in per_rule:
            rule_id = str(raw).strip('"')
            a, r = int(a), int(r)
            n = a + r
            if n >= 20 and a / n >= 0.95:
                suggestions.append(
                    {
                        "kind": "lower_weight",
                        "rule_id": rule_id,
                        "approved": a,
                        "rejected": r,
                        "message": f"{a:,} of {n:,} approvals where {rule_id} fired were approved. "
                        "Consider fewer points, or an allow rule for the common case.",
                    }
                )
            elif n >= 10 and r / n >= 0.5:
                suggestions.append(
                    {
                        "kind": "raise_weight",
                        "rule_id": rule_id,
                        "approved": a,
                        "rejected": r,
                        "message": f"{r:,} of {n:,} approvals where {rule_id} fired were rejected. "
                        "Consider more points, or a deny rule if they are never acceptable.",
                    }
                )
        if total >= 200:
            config = await RiskService(self.session).current_config(tenant_id)
            for rule in config.rules:
                if rule.id not in fired:
                    suggestions.append(
                        {
                            "kind": "never_fired",
                            "rule_id": rule.id,
                            "approved": 0,
                            "rejected": 0,
                            "message": f"{rule.id} didn't fire in {total:,} decisions. "
                            "Check its feature and condition, or remove it.",
                        }
                    )
        m_a, m_r = int(medium[0]), int(medium[1])
        if m_a + m_r >= 50 and m_a / (m_a + m_r) >= 0.98:
            suggestions.append(
                {
                    "kind": "medium_threshold",
                    "rule_id": None,
                    "approved": m_a,
                    "rejected": m_r,
                    "message": f"{m_a:,} of {m_a + m_r:,} MEDIUM approvals were approved. "
                    "Reviewers may be rubber-stamping: raise the MEDIUM threshold "
                    "or allow the common cases.",
                }
            )
        return {"decisions": total, "suggestions": suggestions}


def _with_avg(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "score_sum"}
    out["avg_score"] = round(row["score_sum"] / row["actions"], 1) if row["actions"] else None
    return out


def _anomaly(
    agent_id: str, name: str, kind: str, current: float, baseline: float, detail: str
) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "name": name,
        "kind": kind,
        "current": current,
        "baseline": baseline,
        "detail": detail,
    }


def _round(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


async def refresh_rollups(session: AsyncSession) -> None:
    """Refresh the daily risk rollup without blocking readers (16.10)."""
    await session.execute(
        text("REFRESH MATERIALIZED VIEW CONCURRENTLY reinly.analytics_risk_daily")
    )
    await session.execute(
        text(
            "INSERT INTO reinly.analytics_refresh (name, refreshed_at) "
            "VALUES ('risk_daily', now()) "
            "ON CONFLICT (name) DO UPDATE SET refreshed_at = excluded.refreshed_at"
        )
    )
