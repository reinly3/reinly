"""Cost tracker end to end (Phase 15): usage, pricing, summaries, export and budgets."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.audit.models import AuditLog
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.ids import new_id
from reinly_server.costs.models import BudgetAlert, LlmUsage
from reinly_server.costs.notify import notify_budget_alerts
from reinly_server.tokens.client import _record_llm_usage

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


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    approver: dict[str, str]
    auditor: dict[str, str]


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    with api_client(settings_for_test()) as client:

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("approver"), headers("auditor"))


def agent(s: Setup, **body: Any) -> tuple[str, dict[str, str]]:
    body.setdefault("roles", ["developer"])
    r = s.client.post("/v1/agents", json={"name": s.world.name(), **body}, headers=s.admin)
    assert r.status_code == 201, r.text
    key = r.json()["api_key"]["api_key"]
    token = s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return r.json()["agent"]["agent_id"], bearer(token)


def record(model: str = "gpt-5.4", inp: int = 1000, out: int = 500, **extra: Any) -> dict[str, Any]:
    return {
        "provider": "openai",
        "model": model,
        "input_tokens": inp,
        "output_tokens": out,
        "occurred_at": extra.pop("occurred_at", datetime.now(UTC).isoformat()),
        **extra,
    }


def report(s: Setup, token: dict[str, str], *records: dict[str, Any]) -> httpx.Response:
    return s.client.post("/v1/usage", json={"records": list(records)}, headers=token)


def add_price(s: Setup, model: str, inp: str, out: str, **extra: Any) -> httpx.Response:
    return s.client.post(
        "/v1/costs/pricing",
        json={"provider": "openai", "model": model, "input_per_mtok": inp, "output_per_mtok": out,
              **extra},
        headers=s.admin,
    )  # fmt: skip


def summary(s: Setup, **params: str) -> dict[str, Any]:
    r = s.client.get("/v1/costs/summary", params=params, headers=s.auditor)
    assert r.status_code == 200, r.text
    assert_matches("CostSummary", r)
    body: dict[str, Any] = r.json()
    return body


# ------------------------------------------------------------------ usage and pricing


def test_usage_is_stored_unpriced_then_priced_when_the_price_arrives(setup: Setup) -> None:
    _, token = agent(setup)
    r = report(setup, token, record(inp=1234, out=567), record(model="gpt-5.4-mini-2026", inp=10))
    assert r.status_code == 202, r.text
    assert r.json() == {"accepted": 2, "unpriced": 2}
    assert summary(setup)["unpriced_records"] == 2

    earlier = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    added = add_price(setup, "gpt-5.4", "2.50", "15.00", effective_from=earlier)
    assert added.status_code == 201, added.text
    assert_matches("ModelPrice", added)
    body = summary(setup)
    # 1234 x 2.50/1M + 567 x 15/1M = 0.003085 + 0.008505, exactly. The -mini model has no price
    # of its own and "gpt-5.4" is a prefix on a separator, so it uses the gpt-5.4 price too:
    # 10 x 2.50/1M + 500 x 15/1M = 0.000025 + 0.0075.
    assert Decimal(body["total_usd"]) == Decimal("0.011590") + Decimal("0.007525")
    assert body["unpriced_records"] == 0
    assert body["input_tokens"] == 1244


def test_new_usage_is_priced_at_ingestion_with_exact_decimals(setup: Setup) -> None:
    _, token = agent(setup)
    assert add_price(setup, "gpt-5.5", "5", "30").status_code == 201
    r = report(setup, token, *[record(model="gpt-5.5", inp=333, out=77) for _ in range(300)])
    assert r.json() == {"accepted": 300, "unpriced": 0}
    total = Decimal(summary(setup)["total_usd"])
    assert total == (Decimal(333) * 5 + Decimal(77) * 30) / 1_000_000 * 300  # 0.152 x ... exact


def test_bad_batches_are_refused_whole(setup: Setup) -> None:
    alpha_id, alpha = agent(setup)
    _, beta = agent(setup)
    proposed = setup.client.post(
        "/v1/actions",
        json={"action": {"schema_version": "1.0", "type": "file_read",
                         "target": {"kind": "file", "root": "workspace", "path": "a"},
                         "parameters": {}}, "wait_seconds": 0},
        headers=alpha,
    )  # fmt: skip
    action_id = proposed.json()["action_id"]
    # Linking usage to an action is fine for its own agent...
    assert report(setup, alpha, record(action_id=action_id)).status_code == 202
    # ...but not for another agent, and the whole batch is refused.
    bad = report(setup, beta, record(), record(action_id=action_id))
    assert_problem(bad, 422, "VALIDATION_ERROR")
    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    assert_problem(report(setup, beta, record(occurred_at=future)), 422, "VALIDATION_ERROR")
    assert_problem(report(setup, beta, record(inp=-1)), 422, "VALIDATION_ERROR")
    assert summary(setup)["records"] == 1
    assert alpha_id


def test_usage_needs_an_agent_token(setup: Setup) -> None:
    assert setup.client.post("/v1/usage", json={"records": [record()]}).status_code == 401
    r = setup.client.post("/v1/usage", json={"records": [record()]}, headers=setup.admin)
    assert r.status_code == 401


def test_pricing_history_starter_prices_and_permissions(setup: Setup) -> None:
    assert_problem(
        setup.client.post("/v1/costs/pricing/starter", headers=setup.approver), 403, "FORBIDDEN"
    )
    starter = setup.client.post("/v1/costs/pricing/starter", headers=setup.admin)
    assert starter.status_code == 200, starter.text
    assert_matches("PriceList", starter)
    first = starter.json()["items"]
    assert {(p["provider"], p["model"]) for p in first} >= {("openai", "gpt-5.5")}
    again = setup.client.post("/v1/costs/pricing/starter", headers=setup.admin).json()["items"]
    assert len(again) == len(first)  # nothing added twice

    newer = add_price(setup, "gpt-5.5", "4.00", "25.00", change_note="price cut")
    assert newer.status_code == 201
    listed = setup.client.get("/v1/costs/pricing", headers=setup.auditor).json()["items"]
    rows = [p for p in listed if p["model"] == "gpt-5.5"]
    assert [p["input_per_mtok"] for p in rows][:2] == ["4.000000", "5.000000"]
    assert [p["current"] for p in rows] == [True, False]
    when = rows[0]["effective_from"]
    clash = add_price(setup, "gpt-5.5", "1", "1", effective_from=when)
    assert_problem(clash, 409, "CONFLICT")
    assert_problem(add_price(setup, "gpt-x", "-1", "1"), 422, "VALIDATION_ERROR")


def test_summary_groups_by_day_agent_and_model(setup: Setup) -> None:
    a_id, a = agent(setup)
    b_id, b = agent(setup)
    assert (
        add_price(
            setup, "gpt-5.4", "100000", "0", effective_from="2026-01-01T00:00:00Z"
        ).status_code
        == 201
    )  # $0.10 a token
    now = datetime.now(UTC)
    report(setup, a, record(inp=30, out=0, occurred_at=now.isoformat()))
    report(setup, a, record(inp=20, out=0, occurred_at=(now - timedelta(days=1)).isoformat()))
    report(setup, b, record(inp=10, out=0, occurred_at=now.isoformat()))
    body = summary(setup, tz="UTC")
    assert Decimal(body["total_usd"]) == 6
    by_agent = {x["agent_id"]: Decimal(x["cost_usd"]) for x in body["by_agent"]}
    assert by_agent == {a_id: 5, b_id: 1}
    assert [x["agent_id"] for x in body["by_agent"]] == [a_id, b_id]  # most expensive first
    days = {x["date"]: Decimal(x["cost_usd"]) for x in body["by_day"]}
    assert days == {now.date().isoformat(): 4, (now - timedelta(days=1)).date().isoformat(): 2}
    assert body["by_model"][0]["model"] == "gpt-5.4"
    narrow = summary(setup, **{"from": now.date().isoformat(), "to": now.date().isoformat()})
    assert Decimal(narrow["total_usd"]) == 4
    for params in ({"from": "2026-12-31", "to": "2026-01-01"}, {"from": "2024-01-01"},
                   {"tz": "Mars/Base"}):  # fmt: skip
        r = setup.client.get("/v1/costs/summary", params=params, headers=setup.admin)
        assert_problem(r, 422, "VALIDATION_ERROR")


def test_export_is_csv_and_neutralises_formulas(setup: Setup) -> None:
    _, token = agent(setup)
    report(setup, token, record(model="=cmd|' /c calc'!A1"), record())
    assert setup.client.get("/v1/costs/export", headers=setup.approver).status_code == 403
    r = setup.client.get("/v1/costs/export", headers=setup.auditor)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0][:3] == ["occurred_at", "agent_id", "agent_name"]
    models = sorted(row[6] for row in rows[1:])
    assert models == ["'=cmd|' /c calc'!a1", "gpt-5.4"]  # lower-cased, then neutralised


def test_overview_shows_todays_cost(setup: Setup) -> None:
    overview = setup.client.get("/v1/metrics/overview", headers=setup.admin).json()
    assert overview["cost_today_usd"] is None  # nothing reported yet
    _, token = agent(setup)
    add_price(setup, "gpt-5.4", "2", "8", effective_from="2026-01-01T00:00:00Z")
    report(setup, token, record(inp=1_000_000, out=500_000))
    overview = setup.client.get("/v1/metrics/overview", headers=setup.admin).json()
    assert overview["cost_today_usd"] == 6.0


# ------------------------------------------------------------------ budgets


def audit_types(agent_id: str) -> list[str]:
    async def work(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == agent_id, AuditLog.event_type.like("budget.%"))
            .order_by(AuditLog.id)
        )
        return list(rows)

    return run_db(work)


def test_budget_alerts_once_and_auto_suspends(setup: Setup) -> None:
    agent_id, token = agent(setup)
    add_price(setup, "gpt-5.4", "100000", "0", effective_from="2026-01-01T00:00:00Z")  # $0.10/token
    assert_problem(
        setup.client.put(f"/v1/agents/{agent_id}/budget", json={"daily_usd": 10},
                         headers=setup.approver),
        403, "FORBIDDEN",
    )  # fmt: skip
    put = setup.client.put(
        f"/v1/agents/{agent_id}/budget",
        json={"daily_usd": "10.00", "alert_percent": 50, "auto_suspend": True},
        headers=setup.admin,
    )
    assert put.status_code == 200, put.text
    assert_matches("AgentBudget", put)

    report(setup, token, record(inp=40, out=0))  # $4: below 50 %
    assert audit_types(agent_id) == ["budget.set"]
    report(setup, token, record(inp=20, out=0))  # $6: warning
    report(setup, token, record(inp=10, out=0))  # $7: no second warning
    assert audit_types(agent_id) == ["budget.set", "budget.alert"]
    assert (
        setup.client.get(f"/v1/agents/{agent_id}", headers=setup.admin).json()["status"] == "active"
    )

    r = report(setup, token, record(inp=50, out=0))  # $12: exceeded -> suspended
    assert r.status_code == 202
    assert audit_types(agent_id) == ["budget.set", "budget.alert", "budget.alert"]
    agent_out = setup.client.get(f"/v1/agents/{agent_id}", headers=setup.admin).json()
    assert agent_out["status"] == "suspended"
    assert agent_out["status_reason"].startswith("Automatic budget stop: day budget $10.00")
    proposed = setup.client.post(
        "/v1/actions",
        json={"action": {"schema_version": "1.0", "type": "file_read",
                         "target": {"kind": "file", "root": "workspace", "path": "a"},
                         "parameters": {}}},
        headers=token,
    )  # fmt: skip
    assert proposed.status_code == 403
    # A suspended agent can still report what it spent.
    assert report(setup, token, record(inp=10, out=0)).status_code == 202

    budget = setup.client.get(f"/v1/agents/{agent_id}/budget", headers=setup.auditor).json()
    assert Decimal(budget["spent_today_usd"]) == 13
    assert Decimal(budget["daily_usd"]) == 10

    async def alerts(session: AsyncSession) -> list[tuple[str, bool]]:
        rows = await session.scalars(
            select(BudgetAlert).where(BudgetAlert.agent_id == agent_id).order_by(BudgetAlert.id)
        )
        return [(a.level, a.suspended) for a in rows]

    assert run_db(alerts) == [("warning", False), ("exceeded", True)]


def test_budget_without_auto_suspend_only_alerts(setup: Setup) -> None:
    agent_id, token = agent(setup)
    add_price(setup, "gpt-5.4", "100000", "0", effective_from="2026-01-01T00:00:00Z")
    setup.client.put(f"/v1/agents/{agent_id}/budget", json={"monthly_usd": 2}, headers=setup.admin)
    report(setup, token, record(inp=30, out=0))
    assert (
        setup.client.get(f"/v1/agents/{agent_id}", headers=setup.admin).json()["status"] == "active"
    )
    assert audit_types(agent_id).count("budget.alert") == 2  # warning and exceeded, month


def test_budget_validation_and_delete(setup: Setup) -> None:
    agent_id, _ = agent(setup)
    url = f"/v1/agents/{agent_id}/budget"
    assert_problem(setup.client.get(url, headers=setup.admin), 404, "NOT_FOUND")
    assert_problem(setup.client.put(url, json={}, headers=setup.admin), 422, "VALIDATION_ERROR")
    assert_problem(
        setup.client.put(url, json={"daily_usd": 0}, headers=setup.admin), 422, "VALIDATION_ERROR"
    )
    assert setup.client.put(url, json={"daily_usd": 5}, headers=setup.admin).status_code == 200
    assert setup.client.delete(url, headers=setup.admin).status_code == 204
    assert_problem(setup.client.delete(url, headers=setup.admin), 404, "NOT_FOUND")
    other = "agt_01JFAKEAGENT00000000000000"
    assert_problem(setup.client.get(f"/v1/agents/{other}/budget", headers=setup.admin), 404,
                   "NOT_FOUND")  # fmt: skip


# ------------------------------------------------------------------ gateway usage and webhook


def test_usage_from_a_governed_llm_api_call_is_recorded(setup: Setup) -> None:
    agent_id, token = agent(setup)
    priced = setup.client.post(
        "/v1/costs/pricing",
        json={"provider": "anthropic", "model": "claude-haiku-4-5", "input_per_mtok": "1",
              "output_per_mtok": "5", "effective_from": "2026-01-01T00:00:00Z"},
        headers=setup.admin,
    )  # fmt: skip
    assert priced.status_code == 201, priced.text

    async def work(session: AsyncSession) -> None:
        action = Action(
            id=new_id("act"), tenant_id=setup.world.tenant_id,
            agent_id=agent_id, type="api_call", resource="http:https://api.anthropic.com/v1/messages",
            status="executing", enforcement_mode="gateway",
            action_hash="sha256:" + "0" * 64,
            canonical_action={"type": "api_call",
                              "target": {"kind": "http", "url": "https://api.anthropic.com/v1/messages"},
                              "parameters": {"method": "POST"}},
        )  # fmt: skip
        session.add(action)
        await session.flush()
        body = json.dumps({"model": "claude-haiku-4-5-20251001",
                           "usage": {"input_tokens": 2000, "output_tokens": 400}})  # fmt: skip
        await _record_llm_usage(session, action, {"body": body}, datetime.now(UTC))
        await _record_llm_usage(session, action, {"body": "not json"}, datetime.now(UTC))

    run_db(work)

    async def rows(session: AsyncSession) -> list[tuple[str, str, Decimal | None]]:
        found = await session.scalars(select(LlmUsage).where(LlmUsage.agent_id == agent_id))
        return [(r.source, r.model, r.cost_usd) for r in found]

    # The non-JSON response is ignored. 2000 x $1/M + 400 x $5/M = $0.004.
    assert run_db(rows) == [("gateway", "claude-haiku-4-5-20251001", Decimal("0.0040000000"))]
    assert token


def test_budget_alerts_are_sent_once_to_the_signed_webhook(setup: Setup) -> None:
    agent_id, token = agent(setup)
    add_price(setup, "gpt-5.4", "100000", "0", effective_from="2026-01-01T00:00:00Z")
    setup.client.put(f"/v1/agents/{agent_id}/budget", json={"daily_usd": 1}, headers=setup.admin)
    report(setup, token, record(inp=20, out=0))
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    secret = "whsec-test-" + "x" * 20  # obviously fake
    settings = settings_for_test(approval_webhook_url="https://hooks.example.test/reinly",
                                 approval_webhook_secret=secret)  # fmt: skip

    async def send() -> int:
        engine = create_engine(settings)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await notify_budget_alerts(create_session_factory(engine), settings, client)
        finally:
            await client.aclose()
            await engine.dispose()

    assert asyncio.run(send()) >= 2
    mine = [r for r in seen if json.loads(r.content)["agent_id"] == agent_id]
    assert {json.loads(r.content)["level"] for r in mine} == {"warning", "exceeded"}
    for r in mine:
        assert r.headers["X-Reinly-Event"] == "budget.alert"
        expected = hmac.new(secret.encode(), r.headers["X-Reinly-Timestamp"].encode() + b"."
                            + r.content, hashlib.sha256).hexdigest()  # fmt: skip
        assert r.headers["X-Reinly-Signature"] == "sha256=" + expected
    seen.clear()
    asyncio.run(send())
    assert not [r for r in seen if json.loads(r.content)["agent_id"] == agent_id]
