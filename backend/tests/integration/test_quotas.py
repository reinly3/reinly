"""Quotas per agent and per tenant (task 18.14)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core import rate_limit

from .auth_helpers import World, api_client, assert_problem, bearer, login, make_world, run_db
from .auth_helpers import settings_for_test as make_settings
from .test_decisions import read, set_base


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    approver: dict[str, str]


def _clear_of_the_minute_boundary() -> None:
    """Counters use fixed one-minute windows; don't start a test in the last seconds."""
    left = 60 - time.time() % 60
    if left < 8:
        time.sleep(left + 0.2)


@pytest.fixture
def make() -> Iterator[Any]:
    clients: list[Any] = []

    def build(**overrides: Any) -> Setup:
        _clear_of_the_minute_boundary()
        world = make_world()
        context = api_client(make_settings(**overrides))
        client = context.__enter__()
        clients.append(context)
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        approver = bearer(login(client, world.users["approver"])["access_token"])
        return Setup(client, world, admin, approver)

    yield build
    for context in clients:
        context.__exit__(None, None, None)


def agent(s: Setup) -> dict[str, str]:
    body = {"name": s.world.name(), "roles": ["developer"]}
    key = s.client.post("/v1/agents", json=body, headers=s.admin).json()["api_key"]["api_key"]
    return bearer(s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"])


def propose(s: Setup, headers: dict[str, str]) -> Any:
    return s.client.post("/v1/actions", json={"action": read(), "wait_seconds": 0}, headers=headers)


def test_an_agent_over_its_quota_waits_and_others_carry_on(make: Any) -> None:
    s = make(agent_actions_per_minute=3)
    busy, other = agent(s), agent(s)
    for _ in range(3):
        assert propose(s, busy).status_code == 200
    refused = propose(s, busy)
    assert_problem(refused, 429, "RATE_LIMITED")
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    assert "this agent" in refused.json()["detail"]
    assert propose(s, other).status_code == 200


def test_a_tenant_quota_covers_all_its_agents(make: Any) -> None:
    s = make(tenant_actions_per_minute=4)
    first, second = agent(s), agent(s)
    for headers in (first, second, first, second):
        assert propose(s, headers).status_code == 200
    assert_problem(propose(s, first), 429, "RATE_LIMITED")
    assert_problem(propose(s, second), 429, "RATE_LIMITED")


def test_pending_approvals_are_capped_per_agent(make: Any) -> None:
    s = make(agent_max_pending_approvals=2)
    flooding = agent(s)
    set_base(s, 40)  # every read now needs approval
    approvals = []
    for _ in range(2):
        body = propose(s, flooding).json()
        assert body["status"] == "pending_approval"
        approvals.append(body["approval"]["approval_id"])
    refused = propose(s, flooding)
    assert_problem(refused, 429, "RATE_LIMITED")
    assert refused.headers["Retry-After"] == "30"
    assert "waiting for approval" in refused.json()["detail"]
    assert propose(s, agent(s)).json()["status"] == "pending_approval"  # others are unaffected

    rejected = s.client.post(
        f"/v1/approvals/{approvals[0]}/reject", json={"reason": "not now"}, headers=s.approver
    )
    assert rejected.status_code == 200, rejected.text
    assert propose(s, flooding).json()["status"] == "pending_approval"


def test_the_quota_store_failing_refuses_the_proposal(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = make()
    headers = agent(s)

    async def broken(self: Any, key: str, now: float | None = None) -> Any:
        if self.prefix.startswith("quota:"):
            raise RedisConnectionError("redis is down")
        return await original(self, key, now)

    original = rate_limit.RateLimiter.hit
    monkeypatch.setattr(rate_limit.RateLimiter, "hit", broken)
    assert_problem(propose(s, headers), 503, "GOVERNANCE_UNAVAILABLE")


def test_quotas_can_be_turned_off(make: Any) -> None:
    s = make(agent_actions_per_minute=0, tenant_actions_per_minute=0, agent_max_pending_approvals=0)
    headers = agent(s)
    for _ in range(5):
        assert propose(s, headers).status_code == 200


def test_per_minute_quotas_follow_the_rate_limit_switch(make: Any) -> None:
    s = make(rate_limit_enabled=False, agent_actions_per_minute=1, agent_max_pending_approvals=1)
    headers = agent(s)
    assert propose(s, headers).status_code == 200
    assert propose(s, headers).status_code == 200  # per-minute quota off with rate limiting
    set_base(s, 40)
    assert propose(s, headers).json()["status"] == "pending_approval"
    assert_problem(propose(s, headers), 429, "RATE_LIMITED")  # the pending cap still applies


def test_the_pending_count_has_its_own_index() -> None:
    async def plan(session: AsyncSession) -> str:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        rows = await session.execute(
            text(
                "EXPLAIN SELECT count(*) FROM reinly.actions "
                "WHERE agent_id = 'agt_x' AND status = 'pending_approval'"
            )
        )
        return "\n".join(r[0] for r in rows)

    assert "ix_actions_agent_pending" in run_db(plan)
