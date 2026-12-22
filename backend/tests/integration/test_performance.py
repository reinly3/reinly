"""Performance guards (task 18.8).

* A LOW proposal uses a bounded number of SQL statements. Each statement costs CPU on the
  API and on PostgreSQL, and that cost decides throughput (docs/testing/mvp-test-report.md
  §4). Phase 18 removed the duplicate reads; this keeps them out.
* The hot queries have an index to use. With sequential scans switched off the planner
  must still find an index path; if it can't, the query would read the whole table once
  the table is large.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.config import Settings

from .auth_helpers import api_client, bearer, login, make_world, run_db, settings_for_test
from .test_decisions import Setup, agent, read

# 28 on the decision path itself. The pending-approval quota (task 18.14), where present,
# adds exactly one indexed count before the proposal is logged.
QUOTA_STATEMENTS = 1 if "agent_max_pending_approvals" in Settings.model_fields else 0
MAX_STATEMENTS_PER_LOW_PROPOSAL = 28 + QUOTA_STATEMENTS


@pytest.fixture
def quiet() -> Iterator[Setup]:
    """The API with its frequent background loops off, so only the request's SQL counts."""
    settings = settings_for_test(
        audit_sealer_enabled=False, outbox_relay_enabled=False, approval_sweeper_enabled=False
    )
    world = make_world()
    with api_client(settings) as client:
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        yield Setup(client, world, admin)


def test_a_low_proposal_uses_a_bounded_number_of_statements(quiet: Setup) -> None:
    setup = quiet
    developer = agent(setup, roles=["developer"])
    for _ in range(2):  # warm the per-version caches
        setup.client.post("/v1/actions", json={"action": read()}, headers=developer)
    time.sleep(0.5)  # let the start-up passes of the slow loops (budgets, alerts) finish
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(re.sub(r"\s+", " ", statement)[:120])

    event.listen(Engine, "before_cursor_execute", count)
    try:
        reply = setup.client.post("/v1/actions", json={"action": read()}, headers=developer)
    finally:
        event.remove(Engine, "before_cursor_execute", count)
    assert reply.status_code == 200, reply.text
    assert reply.json()["status"] == "approved"
    assert len(statements) <= MAX_STATEMENTS_PER_LOW_PROPOSAL, "\n".join(statements)


HOT_QUERIES = {
    "agent behaviour counters": (
        "SELECT count(*) FROM reinly.actions WHERE agent_id = 'agt_x' "
        "AND received_at >= now() - interval '1 hour'"
    ),
    "dashboard action list": (
        "SELECT id FROM reinly.actions WHERE tenant_id = 'ten_x' ORDER BY received_at DESC LIMIT 50"
    ),
    "open actions sweep": (
        "SELECT id FROM reinly.actions WHERE status = 'pending_approval' ORDER BY updated_at"
    ),
    "pending approvals list": (
        "SELECT id FROM reinly.approvals WHERE tenant_id = 'ten_x' AND status = 'pending' "
        "ORDER BY expires_at"
    ),
    "decisions by category": (
        "SELECT id FROM reinly.decisions WHERE tenant_id = 'ten_x' AND category = 'HIGH' "
        "ORDER BY decided_at DESC LIMIT 50"
    ),
    "kill switch state": (
        "SELECT engaged FROM reinly.kill_switch_state WHERE tenant_id = 'ten_x' "
        "AND agent_id IS NULL ORDER BY changed_at DESC LIMIT 1"
    ),
    "unsealed audit rows": (
        "SELECT id FROM reinly.audit_log WHERE tenant_id = 'ten_x' AND hash IS NULL "
        "ORDER BY id LIMIT 1000"
    ),
    "audit by subject": (
        "SELECT id FROM reinly.audit_log WHERE subject_type = 'action' AND subject_id = 'act_x' "
        "ORDER BY occurred_at DESC"
    ),
    "unpublished outbox": (
        "SELECT id FROM reinly.outbox_events WHERE published_at IS NULL ORDER BY id LIMIT 100"
    ),
    "usage by tenant and day": (
        "SELECT sum(cost_usd) FROM reinly.llm_usage WHERE tenant_id = 'ten_x' "
        "AND occurred_at >= now() - interval '1 day'"
    ),
}


@pytest.mark.parametrize("name", sorted(HOT_QUERIES))
def test_hot_queries_have_an_index(name: str) -> None:
    async def plan(session: AsyncSession) -> str:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        rows = await session.execute(text("EXPLAIN " + HOT_QUERIES[name]))
        return "\n".join(r[0] for r in rows)

    found = run_db(plan)
    assert "Index" in found, f"{name} has no index path:\n{found}"
    assert "Seq Scan" not in found, f"{name} still needs a sequential scan:\n{found}"
