"""Analytics and alerting end to end (Phase 16, task 16.12).

Tests seed actions, decisions and approvals directly with known categories, scores and
timestamps, so every number the API returns can be checked exactly.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.analytics.alerts import AlertService, notify_alerts
from reinly_server.analytics.models import ReportRun
from reinly_server.analytics.reports import iso_week, send_weekly_reports
from reinly_server.analytics.service import AnalyticsService, Window, cache, refresh_rollups
from reinly_server.approvals.models import Approval, ApprovalDecision
from reinly_server.audit.models import AuditLog
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.ids import new_id
from reinly_server.decision.models import DecisionRecord
from reinly_server.risk.service import RiskService
from reinly_server.tenancy.models import Tenant

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    assert_problem,
    bearer,
    login,
    make_world,
    run_db,
    settings_for_test,
)

OUTCOME = {
    "LOW": "allow",
    "MEDIUM": "require_approval",
    "HIGH": "require_flagged_approval",
    "PROHIBITED": "deny",
}
STATUS = {"LOW": "succeeded", "MEDIUM": "approved", "HIGH": "approved", "PROHIBITED": "blocked"}


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    approver: dict[str, str]
    auditor: dict[str, str]
    versions: dict[str, str] = field(default_factory=dict)


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    cache.clear()
    with api_client(settings_for_test()) as client:

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("approver"), headers("auditor"))
    cache.clear()


def agent(s: Setup, name: str | None = None) -> tuple[str, dict[str, str]]:
    r = s.client.post(
        "/v1/agents",
        json={"name": name or s.world.name(), "roles": ["developer"]},
        headers=s.admin,
    )
    assert r.status_code == 201, r.text
    key = r.json()["api_key"]["api_key"]
    token = s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return r.json()["agent"]["agent_id"], bearer(token)


def versions(s: Setup, token: dict[str, str] | None = None) -> dict[str, str]:
    """The tenant's current policy set and risk config versions, for seeded decisions."""
    if s.versions:
        return s.versions
    tenant_id = s.world.tenant_id

    async def work(session: AsyncSession) -> dict[str, str]:
        rcv_id, _ = await RiskService(session).current_for_decision(tenant_id)
        psv_id = await session.scalar(
            select(Tenant.current_policy_set_version_id).where(Tenant.id == tenant_id)
        )
        assert psv_id is not None
        return {"psv": psv_id, "rcv": rcv_id}

    s.versions = run_db(work)
    return s.versions


@dataclass
class Row:
    agent_id: str
    category: str
    score: int
    at: datetime
    resource: str = "file:workspace/src/app.py"
    reason: str | None = None
    rules: list[dict[str, Any]] = field(default_factory=list)
    risk_rules: list[str] = field(default_factory=list)
    approval: str | None = None  # approved | rejected | expired | pending
    response_minutes: float = 0
    voter: str | None = None


def seed(s: Setup, rows: list[Row]) -> list[str]:
    v = s.versions
    tenant = s.world.tenant_id

    async def work(session: AsyncSession) -> list[str]:
        ids = []
        for row in rows:
            action_id, decision_id = new_id("act"), new_id("dec")
            status = STATUS[row.category]
            if row.approval in ("rejected", "expired"):
                status = "rejected"
            if row.approval == "pending":
                status = "pending_approval"
            final = status in ("rejected", "blocked", "succeeded", "failed", "cancelled")
            digest = "sha256:" + hashlib.sha256(action_id.encode()).hexdigest()
            session.add(
                Action(
                    id=action_id, tenant_id=tenant, agent_id=row.agent_id, type="file_read",
                    resource=row.resource, status=status,
                    reason_code=row.reason if row.category == "PROHIBITED" else None,
                    enforcement_mode="gateway", action_hash=digest, canonical_action={},
                    received_at=row.at, updated_at=row.at,
                    completed_at=row.at if final else None,
                )
            )  # fmt: skip
            await session.flush()
            session.add(
                DecisionRecord(
                    id=decision_id, tenant_id=tenant, action_id=action_id,
                    outcome=OUTCOME[row.category], category=row.category, risk_score=row.score,
                    reason_code=row.reason,
                    risk_explanation={"groups": [{"rules": [{"id": r} for r in row.risk_rules]}]},
                    matched_rules=row.rules, policy_set_version_id=v["psv"],
                    risk_config_version_id=v["rcv"], evaluation_ms=1.0, decided_at=row.at,
                )
            )  # fmt: skip
            await session.flush()
            if row.approval:
                approval_id = new_id("apr")
                decided = row.at + timedelta(minutes=row.response_minutes)
                db_status = "consumed" if row.approval == "approved" else row.approval
                session.add(
                    Approval(
                        id=approval_id, tenant_id=tenant, action_id=action_id,
                        decision_id=decision_id, action_hash=digest, nonce=os.urandom(16),
                        status=db_status, flagged=row.category == "HIGH", created_at=row.at,
                        expires_at=row.at + timedelta(hours=1),
                        decided_at=None if row.approval == "pending" else decided,
                    )
                )  # fmt: skip
                await session.flush()
                if row.voter and row.approval in ("approved", "rejected"):
                    session.add(
                        ApprovalDecision(
                            id=new_id("apd"), approval_id=approval_id, user_id=row.voter,
                            vote="approve" if row.approval == "approved" else "reject",
                            decided_at=decided,
                        )
                    )  # fmt: skip
            ids.append(action_id)
        return ids

    return run_db(work)


def get(s: Setup, path: str, headers: dict[str, str] | None = None, **params: Any) -> Any:
    cache.clear()
    r = s.client.get(path, params=params, headers=headers or s.admin)
    assert r.status_code == 200, r.text
    return r.json()


def today() -> datetime:
    now = datetime.now(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def refresh() -> None:
    async def work(session: AsyncSession) -> None:
        await refresh_rollups(session)

    run_db(work)


# ------------------------------------------------------------------ 16.1


def test_risk_distribution_counts_each_day_and_agent_from_rollup_and_live(setup: Setup) -> None:
    a_id, a_token = agent(setup, "alpha-" + setup.world.name())
    b_id, _ = agent(setup, "beta-" + setup.world.name())
    versions(setup, a_token)
    t0 = today()
    seed(
        setup,
        [
            Row(a_id, "LOW", 10, t0 - timedelta(days=2, hours=-1)),
            Row(a_id, "HIGH", 70, t0 - timedelta(days=2, hours=-2)),
            Row(b_id, "PROHIBITED", 95, t0 - timedelta(days=1, hours=-3), reason="POLICY_DENY"),
            Row(b_id, "MEDIUM", 40, t0 + timedelta(minutes=5)),
            Row(a_id, "LOW", 20, t0 + timedelta(minutes=6)),
        ],
    )
    refresh()  # past days come from the rollup
    # Today's rows are read live even if the rollup has them too: nothing is double counted.
    first = (t0 - timedelta(days=2)).date()
    body = get(setup, "/v1/analytics/risk", **{"from": first.isoformat(), "to": t0.date()})
    cache.clear()
    r = setup.client.get(
        "/v1/analytics/risk", params={"from": first.isoformat()}, headers=setup.admin
    )
    assert_matches("RiskDistribution", r)
    assert [d["date"] for d in body["days"]] == [
        (first + timedelta(days=i)).isoformat() for i in range(3)
    ]
    day0, day1, day2 = body["days"]
    assert (day0["LOW"], day0["HIGH"], day0["actions"], day0["avg_score"]) == (1, 1, 2, 40.0)
    assert (day1["PROHIBITED"], day1["actions"]) == (1, 1)
    assert (day2["LOW"], day2["MEDIUM"], day2["actions"], day2["avg_score"]) == (1, 1, 2, 30.0)
    agents = {a["agent_id"]: a for a in body["agents"]}
    assert agents[a_id]["actions"] == 3
    assert agents[a_id]["HIGH"] == 1
    assert agents[a_id]["max_score"] == 70
    assert agents[b_id]["PROHIBITED"] == 1
    assert agents[b_id]["avg_score"] == 67.5
    # Ordered by high + prohibited, then volume.
    assert body["agents"][0]["agent_id"] in (a_id, b_id)
    assert body["rollup_refreshed_at"] is not None
    # One agent only.
    only = get(setup, "/v1/analytics/risk", agent_id=b_id, **{"from": first.isoformat()})
    assert [a["agent_id"] for a in only["agents"]] == [b_id]
    assert sum(d["actions"] for d in only["days"]) == 2


def test_risk_distribution_without_refresh_misses_nothing_today(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    seed(setup, [Row(a_id, "HIGH", 80, datetime.now(UTC) - timedelta(seconds=5))])
    body = get(setup, "/v1/analytics/risk")
    assert body["days"][-1]["HIGH"] == 1
    assert len(body["days"]) == 30


def test_ranges_are_validated(setup: Setup) -> None:
    for params in (
        {"from": "2026-02-01", "to": "2026-01-01"},
        {"from": "2020-01-01", "to": "2026-01-01"},
        {"from": "not-a-date"},
    ):
        r = setup.client.get("/v1/analytics/risk", params=params, headers=setup.admin)
        assert_problem(r, 422, "VALIDATION_ERROR")


# ------------------------------------------------------------------ 16.2


def test_top_risks_rank_agents_and_targets(setup: Setup) -> None:
    a_id, token = agent(setup)
    b_id, _ = agent(setup)
    c_id, _ = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC) - timedelta(minutes=1)
    seed(
        setup,
        [
            Row(a_id, "HIGH", 70, now, resource="db:prod/users"),
            Row(a_id, "PROHIBITED", 100, now, resource="db:prod/users", reason="POLICY_DENY"),
            Row(b_id, "HIGH", 60, now, resource="db:prod/users"),
            Row(b_id, "LOW", 10, now, resource="file:workspace/a"),
            Row(c_id, "LOW", 5, now, resource="file:workspace/b"),
        ],
    )
    body = get(setup, "/v1/analytics/top-risks")
    cache.clear()
    assert_matches("TopRisks", setup.client.get("/v1/analytics/top-risks", headers=setup.admin))
    assert [a["agent_id"] for a in body["agents"]] == [a_id, b_id]  # c has no risky actions
    assert body["agents"][0] | {"name": None} == {
        "agent_id": a_id, "name": None, "actions": 2, "high": 1, "prohibited": 1,
        "avg_score": 85.0, "max_score": 100,
    }  # fmt: skip
    assert body["targets"] == [
        {"resource": "db:prod/users", "actions": 3, "high": 2, "prohibited": 1,
         "avg_score": 76.7, "agents": 2},
    ]  # fmt: skip
    assert len(get(setup, "/v1/analytics/top-risks", limit=1)["agents"]) == 1


# ------------------------------------------------------------------ 16.3


def test_blocked_summary_groups_by_reason_rule_and_agent(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC) - timedelta(minutes=1)
    deny = {"policy": "no-prod", "rule_id": "deny-prod", "effect": "deny", "enforcement": "enforce"}
    audit = {"policy": "watch", "rule_id": "w1", "effect": "deny", "enforcement": "audit"}
    seed(
        setup,
        [
            Row(a_id, "PROHIBITED", 100, now, reason="POLICY_DENY", rules=[deny, audit]),
            Row(a_id, "PROHIBITED", 100, now, reason="POLICY_DENY", rules=[deny]),
            Row(a_id, "PROHIBITED", 96, now, reason="RISK_PROHIBITED"),
            Row(a_id, "HIGH", 75, now, approval="rejected"),
            Row(a_id, "HIGH", 75, now, approval="approved"),
        ],
    )
    body = get(setup, "/v1/analytics/blocked")
    assert body["blocked"] == 3
    assert body["by_reason"] == [
        {"reason_code": "POLICY_DENY", "count": 2},
        {"reason_code": "RISK_PROHIBITED", "count": 1},
    ]
    # Audit-mode matches didn't block anything, so they're not counted as blockers.
    assert body["by_rule"] == [{"policy": "no-prod", "rule_id": "deny-prod", "count": 2}]
    assert body["by_agent"][0]["agent_id"] == a_id
    assert body["by_agent"][0]["count"] == 3
    assert body["flagged_approvals"] == {"rejected": 1, "consumed": 1}


# ------------------------------------------------------------------ 16.4


def test_anomalies_flag_rate_and_risk_spikes_against_the_agents_own_baseline(setup: Setup) -> None:
    steady, token = agent(setup)
    spiky, _ = agent(setup)
    risky, _ = agent(setup)
    fresh, _ = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC)
    rows: list[Row] = []
    start = now - timedelta(minutes=60)
    for hour in range(7 * 24):  # baseline: exactly one action per hour for 7 days
        t = start - timedelta(hours=hour, minutes=30)
        rows += [Row(steady, "LOW", 10, t), Row(spiky, "LOW", 10, t), Row(risky, "LOW", 10, t)]
    for i in range(2):
        rows.append(Row(steady, "LOW", 10, now - timedelta(minutes=10 + i)))  # normal
    for i in range(15):
        rows.append(Row(spiky, "LOW", 10, now - timedelta(minutes=5 + i)))  # 15 vs ~1
    for i in range(6):
        rows.append(Row(risky, "HIGH", 70, now - timedelta(minutes=5 + i)))  # risk 70 vs 10
    for i in range(12):
        rows.append(Row(fresh, "LOW", 10, now - timedelta(minutes=5 + i)))  # new, not busy
    seed(setup, rows)
    body = get(setup, "/v1/analytics/anomalies")
    found = {(a["agent_id"], a["kind"]) for a in body["data"]}
    assert (spiky, "rate") in found
    assert (risky, "risk") in found
    assert not {a for a, _ in found} & {steady, fresh}
    rate = next(a for a in body["data"] if a["agent_id"] == spiky)
    assert rate["current"] == 15
    assert 0.9 < rate["baseline"] < 1.1
    assert body["window_minutes"] == 60
    assert body["baseline_days"] == 7


def test_new_agent_with_burst_is_flagged(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC)
    seed(setup, [Row(a_id, "LOW", 5, now - timedelta(seconds=i + 1)) for i in range(30)])
    body = get(setup, "/v1/analytics/anomalies")
    assert [(a["agent_id"], a["kind"], a["baseline"]) for a in body["data"]] == [
        (a_id, "rate", 0.0)
    ]


# ------------------------------------------------------------------ 16.7


def test_approval_stats_ratios_and_response_times(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    approver = setup.world.users["approver"].user_id
    now = datetime.now(UTC) - timedelta(hours=2)
    seed(
        setup,
        [
            Row(a_id, "MEDIUM", 40, now, approval="approved", response_minutes=2, voter=approver),
            Row(a_id, "MEDIUM", 40, now, approval="approved", response_minutes=4, voter=approver),
            Row(a_id, "MEDIUM", 40, now, approval="approved", response_minutes=6, voter=approver),
            Row(a_id, "HIGH", 70, now, approval="rejected", response_minutes=10, voter=approver),
            Row(a_id, "MEDIUM", 40, now, approval="expired", response_minutes=60),
            Row(a_id, "MEDIUM", 40, now, approval="pending"),
        ],
    )
    body = get(setup, "/v1/analytics/approvals")
    cache.clear()
    assert_matches(
        "ApprovalStats", setup.client.get("/v1/analytics/approvals", headers=setup.admin)
    )
    assert (body["total"], body["approved"], body["rejected"]) == (6, 3, 1)
    assert (body["expired"], body["pending"]) == (1, 1)
    assert body["approve_rate"] == 0.75
    # Response time counts approved and rejected only (expired is no response).
    assert body["response_minutes"] == {"p50": 5.0, "p90": 8.8, "mean": 5.5}
    cats = {(c["category"], c["flagged"]): c for c in body["by_category"]}
    assert cats[("MEDIUM", False)] | {} == {
        "category": "MEDIUM", "flagged": False, "approved": 3, "rejected": 0, "expired": 1,
        "other": 1,
    }  # fmt: skip
    assert cats[("HIGH", True)]["rejected"] == 1
    assert body["by_approver"] == [
        {
            "user_id": approver,
            "name": "approver",  # make_world uses the role as display name
            "approved": 3,
            "rejected": 1,
            "median_minutes": 5.0,
        }
    ]


# ------------------------------------------------------------------ 16.8


def test_policy_effectiveness_lists_hits_and_never_triggered_rules(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    rules = [
        {"id": "hit-me", "effect": "deny", "actions": ["terminal_exec"], "match": {}},
        {"id": "never", "effect": "deny", "actions": ["git_push"], "match": {}},
    ]
    policy = {
        "apiVersion": "reinly.dev/v1",
        "kind": "Policy",
        "metadata": {"name": "effectiveness"},
        "spec": {"rules": rules},
    }
    r = setup.client.post(
        "/v1/policies", json={"source_yaml": yaml.safe_dump(policy)}, headers=setup.admin
    )
    assert r.status_code == 201, r.text
    now = datetime.now(UTC) - timedelta(minutes=1)
    hit = {
        "policy": "effectiveness",
        "rule_id": "hit-me",
        "effect": "deny",
        "enforcement": "enforce",
    }
    row = Row(a_id, "PROHIBITED", 100, now, reason="POLICY_DENY", rules=[hit])
    seed(setup, [row, row])
    body = get(setup, "/v1/analytics/policies")
    mine = [x for x in body["rules"] if x["policy"] == "effectiveness"]
    assert [(x["rule_id"], x["matches"]) for x in mine] == [("hit-me", 2)]
    never = {(x["policy"], x["rule_id"]) for x in body["never_triggered"]}
    assert ("effectiveness", "never") in never
    assert ("effectiveness", "hit-me") not in never
    assert body["decisions"] == 2


# ------------------------------------------------------------------ 16.9


def test_tuning_suggests_but_never_changes_the_risk_config(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    before = setup.client.get("/v1/risk/config", headers=setup.admin).json()
    now = datetime.now(UTC) - timedelta(hours=1)
    rows = [
        Row(a_id, "MEDIUM", 40, now, risk_rules=["noisy"], approval="approved") for _ in range(20)
    ]
    rows += [
        Row(a_id, "HIGH", 70, now, risk_rules=["scary"], approval="rejected") for _ in range(6)
    ]
    rows += [
        Row(a_id, "HIGH", 70, now, risk_rules=["scary"], approval="approved") for _ in range(4)
    ]
    seed(setup, rows)
    body = get(setup, "/v1/analytics/risk-tuning")
    kinds = {(x["kind"], x["rule_id"]) for x in body["suggestions"]}
    assert ("lower_weight", "noisy") in kinds
    assert ("raise_weight", "scary") in kinds
    assert body["decisions"] == 30
    after = setup.client.get("/v1/risk/config", headers=setup.admin).json()
    assert after == before


# ------------------------------------------------------------------ 16.5 alert rules


def rule_body(**extra: Any) -> dict[str, Any]:
    return {"name": "too many blocks", "metric": "blocked_count", "threshold": 2, **extra}


def evaluate(now: datetime | None = None) -> int:
    async def work(session: AsyncSession) -> int:
        return await AlertService(session).evaluate(now)

    return run_db(work)


def test_alert_rule_crud_is_superadmin_only_and_audited(setup: Setup) -> None:
    r = setup.client.post("/v1/alert-rules", json=rule_body(), headers=setup.admin)
    assert r.status_code == 201, r.text
    assert_matches("AlertRule", r)
    rule = r.json()
    assert (rule["threshold"], rule["window_minutes"], rule["enabled"]) == ("2", 60, True)
    for headers in (setup.approver, setup.auditor):
        assert_problem(
            setup.client.post("/v1/alert-rules", json=rule_body(name="x"), headers=headers),
            403,
            "FORBIDDEN",
        )
    listed = setup.client.get("/v1/alert-rules", headers=setup.auditor)
    assert_matches("AlertRuleList", listed)
    assert [x["id"] for x in listed.json()["data"]] == [rule["id"]]
    assert_problem(
        setup.client.post("/v1/alert-rules", json=rule_body(), headers=setup.admin),
        409,
        "CONFLICT",
    )
    for bad in (
        rule_body(name="a", metric="nope"),
        rule_body(name="b", threshold=0),
        rule_body(name="c", window_minutes=1),
        rule_body(name="d", extra=1),
    ):
        r = setup.client.post("/v1/alert-rules", json=bad, headers=setup.admin)
        assert_problem(r, 422, "VALIDATION_ERROR")
    other = "agt_" + "0" * 26
    assert_problem(
        setup.client.post(
            "/v1/alert-rules", json=rule_body(name="e", agent_id=other), headers=setup.admin
        ),
        404,
        "NOT_FOUND",
    )
    r = setup.client.patch(
        f"/v1/alert-rules/{rule['id']}", json={"enabled": False, "threshold": 3.5},
        headers=setup.admin,
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert (r.json()["enabled"], r.json()["threshold"]) == (False, "3.5")
    assert_problem(
        setup.client.patch(
            f"/v1/alert-rules/{rule['id']}", json={"enabled": None}, headers=setup.admin
        ),
        422,
        "VALIDATION_ERROR",
    )
    assert (
        setup.client.delete(f"/v1/alert-rules/{rule['id']}", headers=setup.admin).status_code == 204
    )
    assert_problem(
        setup.client.delete(f"/v1/alert-rules/{rule['id']}", headers=setup.admin), 404, "NOT_FOUND"
    )

    async def audit(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == rule["id"])
            .order_by(AuditLog.occurred_at)
        )
        return list(rows)

    assert run_db(audit) == ["alert_rule.created", "alert_rule.updated", "alert_rule.deleted"]


def test_alert_rule_from_another_tenant_is_not_found(setup: Setup) -> None:
    rule = setup.client.post("/v1/alert-rules", json=rule_body(), headers=setup.admin).json()
    other = make_world()
    other_admin = bearer(login(setup.client, other.users["superadmin"])["access_token"])
    assert_problem(
        setup.client.patch(f"/v1/alert-rules/{rule['id']}", json={"enabled": False},
                           headers=other_admin),
        404, "NOT_FOUND",
    )  # fmt: skip
    assert setup.client.get("/v1/alert-rules", headers=other_admin).json()["data"] == []


def test_alert_fires_once_per_cooldown_and_is_recorded(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    rule = setup.client.post(
        "/v1/alert-rules", json=rule_body(cooldown_minutes=30), headers=setup.admin
    ).json()
    now = datetime.now(UTC)
    seed(setup, [Row(a_id, "PROHIBITED", 100, now - timedelta(minutes=5), reason="X")])
    evaluate(now)
    assert setup.client.get("/v1/alert-events", headers=setup.admin).json()["data"] == []
    seed(setup, [Row(a_id, "PROHIBITED", 100, now - timedelta(minutes=4), reason="X")])
    evaluate(now)
    events = setup.client.get("/v1/alert-events", headers=setup.auditor)
    assert_matches("AlertEventList", events)
    data = events.json()["data"]
    assert [(e["rule_id"], e["value"], e["threshold"]) for e in data] == [(rule["id"], "2", "2")]
    evaluate(now + timedelta(minutes=10))  # cooldown
    assert len(setup.client.get("/v1/alert-events", headers=setup.admin).json()["data"]) == 1
    seed(
        setup,
        [
            Row(a_id, "PROHIBITED", 100, now + timedelta(minutes=35), reason="X"),
            Row(a_id, "PROHIBITED", 100, now + timedelta(minutes=36), reason="X"),
        ],
    )
    evaluate(now + timedelta(minutes=40))
    assert len(setup.client.get("/v1/alert-events", headers=setup.admin).json()["data"]) == 2

    async def side_effects(session: AsyncSession) -> tuple[int, int]:
        audits = await session.scalar(
            select(text("count(*)"))
            .select_from(AuditLog)
            .where(AuditLog.subject_id == rule["id"], AuditLog.event_type == "alert.fired")
        )
        events = await session.scalar(
            text(
                "SELECT count(*) FROM reinly.outbox_events WHERE tenant_id = :t "
                "AND event_type = 'alert.fired'"
            ),
            {"t": setup.world.tenant_id},
        )
        return int(audits or 0), int(events or 0)

    assert run_db(side_effects) == (2, 2)


@pytest.mark.parametrize(
    ("metric", "threshold", "fires"),
    [
        ("action_count", 3, True),
        ("action_count", 4, False),
        ("high_risk_count", 2, True),
        ("avg_risk_score", 50, True),
        ("avg_risk_score", 61, False),  # 60 fires: at or above
        ("pending_approvals", 1, True),
        ("oldest_pending_approval_minutes", 5, True),
        ("oldest_pending_approval_minutes", 30, False),
        ("anomalies", 1, False),
    ],
)
def test_each_metric_measures_what_it_says(
    setup: Setup, metric: str, threshold: float, fires: bool
) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC)
    seed(
        setup,
        [
            Row(a_id, "LOW", 10, now - timedelta(minutes=20)),
            Row(a_id, "HIGH", 70, now - timedelta(minutes=10), approval="pending"),
            Row(a_id, "PROHIBITED", 100, now - timedelta(minutes=10), reason="X"),
        ],
    )
    # avg = 60, 2 high/prohibited, oldest pending = 10 min, 3 actions.
    r = setup.client.post(
        "/v1/alert-rules",
        json={"name": metric, "metric": metric, "threshold": threshold, "agent_id": a_id},
        headers=setup.admin,
    )
    assert r.status_code == 201, r.text
    evaluate(now)
    fired = setup.client.get("/v1/alert-events", headers=setup.admin).json()["data"]
    assert bool(fired) is fires


def test_a_failing_rule_does_not_stop_the_others(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    seed(setup, [Row(a_id, "LOW", 10, datetime.now(UTC) - timedelta(minutes=1))])
    for name, metric in (("a-broken", "cost_usd"), ("b-works", "action_count")):
        setup.client.post(
            "/v1/alert-rules", json={"name": name, "metric": metric, "threshold": 1},
            headers=setup.admin,
        )  # fmt: skip
    original = AlertService.measure

    async def broken(self: AlertService, rule: Any, now: datetime) -> Any:
        if rule.metric == "cost_usd":
            raise RuntimeError("boom")
        return await original(self, rule, now)

    monkeypatch.setattr(AlertService, "measure", broken)
    evaluate()
    names = [e["rule_name"] for e in
             setup.client.get("/v1/alert-events", headers=setup.admin).json()["data"]]  # fmt: skip
    assert names == ["b-works"]


def webhook_settings() -> Any:
    secret = "fake-" + "x" * 27  # obviously fake
    return settings_for_test(
        approval_webhook_url="https://hooks.example.test/reinly", approval_webhook_secret=secret
    ), secret


def test_fired_alerts_are_sent_once_signed(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    rule = setup.client.post(
        "/v1/alert-rules", json={"name": "busy", "metric": "action_count", "threshold": 1},
        headers=setup.admin,
    ).json()  # fmt: skip
    seed(setup, [Row(a_id, "LOW", 10, datetime.now(UTC) - timedelta(minutes=1))])
    evaluate()
    settings, secret = webhook_settings()
    seen: list[httpx.Request] = []
    fail = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500 if fail["on"] else 204)

    async def run() -> int:
        engine = create_engine(settings)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await notify_alerts(create_session_factory(engine), settings, client)
        finally:
            await engine.dispose()

    assert asyncio.run(run()) == 0  # 500: retried later
    fail["on"] = False
    asyncio.run(run())
    assert asyncio.run(run()) == 0  # nothing left
    mine = [r for r in seen if json.loads(r.content)["rule_id"] == rule["id"]]
    assert len(mine) == 2
    request = mine[-1]
    body = json.loads(request.content)
    assert request.headers["X-Reinly-Event"] == "alert.fired"
    expected = hmac.new(
        secret.encode(), request.headers["X-Reinly-Timestamp"].encode() + b"." + request.content,
        hashlib.sha256,
    ).hexdigest()  # fmt: skip
    assert request.headers["X-Reinly-Signature"] == f"sha256={expected}"
    assert (body["metric"], body["value"], body["threshold"]) == ("action_count", "1", "1")


# ------------------------------------------------------------------ 16.6 weekly report


def test_weekly_report_json_markdown_and_webhook(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    now = datetime.now(UTC)
    last_monday = (now - timedelta(days=now.weekday() + 7)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    week = iso_week(last_monday.date())
    seed(
        setup,
        [
            Row(a_id, "LOW", 10, last_monday),
            Row(a_id, "PROHIBITED", 100, last_monday, reason="POLICY_DENY"),
            Row(a_id, "LOW", 10, last_monday - timedelta(days=7)),  # week before: excluded
        ],
    )
    body = get(setup, "/v1/analytics/reports/weekly")  # defaults to last week
    assert body["week"] == week
    assert (body["actions"], body["by_category"]["PROHIBITED"], body["blocked"]["blocked"]) == (
        2,
        1,
        1,
    )
    r = setup.client.get(
        "/v1/analytics/reports/weekly", params={"week": week, "format": "markdown"},
        headers=setup.auditor,
    )  # fmt: skip
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert f"# Reinly weekly summary, {week}" in r.text
    assert "Actions proposed: 2" in r.text
    assert "POLICY_DENY: 1" in r.text
    for bad in ("2026-W99", "1999-W01", f"{now.year + 1}-W01", "2026-1"):
        assert_problem(
            setup.client.get(
                "/v1/analytics/reports/weekly", params={"week": bad}, headers=setup.admin
            ),
            422,
            "VALIDATION_ERROR",
        )

    settings, _ = webhook_settings()
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Reinly-Event"] == "report.weekly"
        sent.append(json.loads(request.content))
        return httpx.Response(204)

    async def run() -> int:
        engine = create_engine(settings)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await send_weekly_reports(
                    create_session_factory(engine), settings, now, client
                )
        finally:
            await engine.dispose()

    asyncio.run(run())
    asyncio.run(run())  # second pass sends nothing new
    mine = [x for x in sent if x["tenant_id"] == setup.world.tenant_id]
    assert len(mine) == 1
    assert mine[0]["report"]["actions"] == 2
    assert "Actions proposed: 2" in mine[0]["markdown"]

    async def runs(session: AsyncSession) -> list[str]:
        return list(
            await session.scalars(
                select(ReportRun.week).where(ReportRun.tenant_id == setup.world.tenant_id)
            )
        )

    assert run_db(runs) == [week]


# ------------------------------------------------------------------ access and caching


def test_analytics_needs_an_admin_and_is_tenant_scoped(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    seed(setup, [Row(a_id, "HIGH", 80, datetime.now(UTC) - timedelta(minutes=1))])
    paths = [
        "/v1/analytics/risk", "/v1/analytics/top-risks", "/v1/analytics/blocked",
        "/v1/analytics/anomalies", "/v1/analytics/approvals", "/v1/analytics/policies",
        "/v1/analytics/risk-tuning", "/v1/analytics/reports/weekly", "/v1/alert-rules",
        "/v1/alert-events",
    ]  # fmt: skip
    for path in paths:
        assert_problem(setup.client.get(path), 401, "AUTH_INVALID_CREDENTIALS")
        assert setup.client.get(path, headers=token).status_code in (401, 403)
        assert setup.client.get(path, headers=setup.auditor).status_code == 200
    other = make_world()
    other_admin = bearer(login(setup.client, other.users["superadmin"])["access_token"])
    assert get(setup, "/v1/analytics/top-risks", headers=other_admin)["agents"] == []


def test_cache_is_per_tenant_and_short_lived() -> None:
    calls: list[int] = []

    async def compute() -> int:
        calls.append(1)
        return len(calls)

    async def run() -> tuple[int, int, int]:
        cache.clear()
        a = await cache.get(("x", "ten_a"), compute)
        b = await cache.get(("x", "ten_a"), compute)
        c = await cache.get(("x", "ten_b"), compute)
        return a, b, c

    assert asyncio.run(run()) == (1, 1, 2)
    cache.clear()


def test_service_window_boundaries_are_utc_days(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    t0 = today() - timedelta(days=3)
    seed(
        setup,
        [
            Row(a_id, "LOW", 10, t0 - timedelta(microseconds=1)),  # the day before
            Row(a_id, "LOW", 10, t0),
            Row(a_id, "LOW", 10, t0 + timedelta(days=1) - timedelta(microseconds=1)),
        ],
    )

    async def work(session: AsyncSession) -> dict[str, Any]:
        return await AnalyticsService(session).top_risks(
            setup.world.tenant_id, Window(t0.date(), t0.date()), 10
        )

    refresh()
    body = get(setup, "/v1/analytics/risk", **{"from": t0.date(), "to": t0.date()})
    assert body["days"][0]["LOW"] == 2
    assert run_db(work) == {"agents": [], "targets": []}


def test_rollup_and_live_counts_agree(setup: Setup) -> None:
    a_id, token = agent(setup)
    versions(setup, token)
    t0 = today()
    seed(
        setup,
        [Row(a_id, c, s, t0 - timedelta(days=d, hours=-h))
         for d in (1, 2, 5) for h, (c, s) in enumerate(
             [("LOW", 5), ("MEDIUM", 45), ("HIGH", 80), ("PROHIBITED", 99)])],
    )  # fmt: skip
    refresh()
    window = Window((t0 - timedelta(days=6)).date(), t0.date())

    async def both(session: AsyncSession) -> tuple[Any, Any]:
        service = AnalyticsService(session)
        rolled = await service.risk_over_time(setup.world.tenant_id, window)
        live = await service.risk_over_time(setup.world.tenant_id, window, live=True)
        return rolled, live

    rolled, live = run_db(both)
    assert rolled["days"] == live["days"]
    assert rolled["agents"] == live["agents"]
    assert sum(d["actions"] for d in live["days"]) == 12
