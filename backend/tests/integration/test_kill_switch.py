"""Kill switch end to end (Phase 11: 11.2-11.12)."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from reinly_gateway.executors.base import ExecutionContext, Outcome
from reinly_gateway.service import Gateway, GatewayRejected
from reinly_server.approvals.models import Approval
from reinly_server.audit.models import AuditLog
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis
from reinly_server.events.service import publish_pending
from reinly_server.killswitch.models import KillSwitchState
from reinly_server.killswitch.service import cache_key
from reinly_server.risk.config import default_content
from reinly_server.tokens.client import GatewayRunner, cancel_in_flight
from reinly_server.tokens.execution import (
    ExecutionTokenSigner,
    TokenRejected,
    public_keys_from_jwks,
    verify_control_token,
)
from reinly_server.tokens.models import ExecutionToken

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
from .test_gateway import Prepared, gateway_settings, issue

STOP = {"reason": "Incident INC-12: unexpected deletes", "confirmation": "STOP ALL AGENTS"}


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    approver: dict[str, str]
    auditor: dict[str, str]

    @property
    def signer(self) -> ExecutionTokenSigner:
        signer: ExecutionTokenSigner = self.client.app.state.container.execution_signer  # type: ignore[attr-defined]
        return signer


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    settings = settings_for_test(control_stream_block_ms=200, control_stream_max_s=3)
    with api_client(settings) as client:

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("approver"), headers("auditor"))


def agent(s: Setup, **body: Any) -> tuple[str, dict[str, str]]:
    body.setdefault("roles", ["developer"])
    response = s.client.post("/v1/agents", json={"name": s.world.name(), **body}, headers=s.admin)
    assert response.status_code == 201, response.text
    created = response.json()
    key = created["api_key"]["api_key"]
    token = s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return created["agent"]["agent_id"], bearer(token)


def read(path: str = "src/app.py") -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }


def propose(s: Setup, token: dict[str, str]) -> httpx.Response:
    return s.client.post("/v1/actions", json={"action": read()}, headers=token)


def set_base(s: Setup, points: int) -> None:
    current = s.client.get("/v1/risk/config", headers=s.admin).json()["version"]
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = points
    response = s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "test"},
        headers={**s.admin, "If-Match": f'"{current}"'},
    )
    assert response.status_code == 200, response.text


def suspend(s: Setup, agent_id: str, reason: str = "misbehaving") -> httpx.Response:
    return s.client.post(f"/v1/agents/{agent_id}/suspend", json={"reason": reason}, headers=s.admin)


def status_of(s: Setup, action_id: str) -> tuple[str, str | None]:
    async def work(session: AsyncSession) -> tuple[str, str | None]:
        from reinly_server.actions.models import Action

        row = (
            await session.execute(
                select(Action.status, Action.reason_code).where(Action.id == action_id)
            )
        ).one()
        return str(row[0]), row[1]

    return run_db(work)


def approval_status(approval_id: str) -> str:
    async def work(session: AsyncSession) -> str:
        return str(await session.scalar(select(Approval.status).where(Approval.id == approval_id)))

    return run_db(work)


# ------------------------------------------------------------------ one agent (11.2, 11.6, 11.7)


def test_suspend_stops_new_actions_and_resume_restores_them(setup: Setup) -> None:
    agent_id, token = agent(setup)
    assert propose(setup, token).status_code == 200
    started = time.monotonic()
    response = suspend(setup, agent_id)
    assert response.status_code == 200, response.text
    assert_matches("Agent", response)
    assert response.json()["status"] == "suspended"
    blocked = propose(setup, token)
    elapsed = time.monotonic() - started
    assert_problem(blocked, 403, "AGENT_SUSPENDED")
    assert blocked.json()["action_id"].startswith("act_")  # the attempt is logged
    assert elapsed < 2.0, f"time to effect {elapsed:.2f}s"  # 11.12 / NFR-08

    assert_problem(suspend(setup, "agt_" + "0" * 26), 404, "NOT_FOUND")
    resumed = setup.client.post(
        f"/v1/agents/{agent_id}/resume", json={"reason": "fixed"}, headers=setup.admin
    )
    assert resumed.json()["status"] == "active"
    assert propose(setup, token).status_code == 200
    assert_problem(
        setup.client.post(f"/v1/agents/{agent_id}/resume", json={"reason": "x" * 3},
                          headers=setup.admin),
        409, "CONFLICT",
    )  # fmt: skip

    async def history(session: AsyncSession) -> list[bool]:
        rows = await session.scalars(
            select(KillSwitchState.engaged)
            .where(KillSwitchState.agent_id == agent_id)
            .order_by(KillSwitchState.id)
        )
        return list(rows)

    assert run_db(history) == [True, False]


def test_only_superadmins_suspend(setup: Setup) -> None:
    agent_id, _ = agent(setup)
    response = setup.client.post(
        f"/v1/agents/{agent_id}/suspend", json={"reason": "nope"}, headers=setup.approver
    )
    assert_problem(response, 403, "FORBIDDEN")


def test_suspend_rejects_pending_and_cancels_approved_work(setup: Setup) -> None:
    set_base(setup, 40)
    agent_id, token = agent(setup)
    pending = propose(setup, token).json()
    approved = propose(setup, token).json()
    vote = setup.client.post(
        f"/v1/approvals/{approved['approval']['approval_id']}/approve",
        json={"reason": "fine"},
        headers=setup.approver,
    )
    assert vote.json()["status"] == "approved"
    assert suspend(setup, agent_id).status_code == 200

    assert status_of(setup, pending["action_id"]) == ("rejected", "AGENT_SUSPENDED")
    assert approval_status(pending["approval"]["approval_id"]) == "rejected"
    assert status_of(setup, approved["action_id"]) == ("cancelled", "CANCELLED_BY_KILL_SWITCH")
    assert approval_status(approved["approval"]["approval_id"]) == "cancelled"
    late = setup.client.post(
        f"/v1/approvals/{pending['approval']['approval_id']}/approve",
        json={"reason": "too late"},
        headers=setup.approver,
    )
    assert_problem(late, 409, "APPROVAL_ALREADY_DECIDED")


def test_suspension_cascades_and_shows_in_the_state(setup: Setup) -> None:
    parent_id, _ = agent(setup)
    child = setup.client.post(
        "/v1/agents",
        json={"name": setup.world.name(), "parent_id": parent_id, "roles": ["developer"]},
        headers=setup.admin,
    )
    assert child.status_code == 201, child.text
    child_id = child.json()["agent"]["agent_id"]
    suspend(setup, parent_id, "parent misbehaving")
    state = setup.client.get("/v1/kill-switch", headers=setup.auditor)
    assert state.status_code == 200, state.text
    assert_matches("KillSwitchState", state)
    suspended = {a["agent_id"]: a for a in state.json()["suspended_agents"]}
    assert suspended[parent_id]["cascade_from"] is None
    assert suspended[child_id]["cascade_from"] == parent_id


# ------------------------------------------------------------------ global stop (11.3, 11.10)


def test_global_stop_needs_reason_confirmation_and_superadmin(setup: Setup) -> None:
    url = "/v1/kill-switch/global/engage"
    assert_problem(setup.client.post(url, json={"reason": "x"}, headers=setup.admin), 422,
                   "VALIDATION_ERROR")  # fmt: skip
    wrong = {"reason": "incident", "confirmation": "stop all agents"}
    assert_problem(setup.client.post(url, json=wrong, headers=setup.admin), 422, "VALIDATION_ERROR")
    assert_problem(setup.client.post(url, json=STOP, headers=setup.approver), 403, "FORBIDDEN")
    assert (
        setup.client.get("/v1/kill-switch", headers=setup.admin).json()["global_engaged"] is False
    )


def test_global_stop_blocks_every_agent_and_release_restores(setup: Setup) -> None:
    set_base(setup, 40)
    first_id, first = agent(setup)
    _, second = agent(setup)
    waiting = propose(setup, first).json()
    assert waiting["status"] == "pending_approval"

    started = time.monotonic()
    engaged = setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin)
    assert engaged.status_code == 200, engaged.text
    assert_matches("KillSwitchState", engaged)
    body = engaged.json()
    assert body["global_engaged"] is True
    assert body["global_reason"] == STOP["reason"]
    assert body["global_changed_by"] == setup.world.users["superadmin"].user_id
    for token in (first, second):
        blocked = propose(setup, token)
        assert_problem(blocked, 403, "KILL_SWITCH_ACTIVE")
    assert time.monotonic() - started < 2.0  # 11.12
    assert status_of(setup, waiting["action_id"]) == ("rejected", "KILL_SWITCH_ACTIVE")
    me = setup.client.get("/v1/agents/me", headers=first).json()
    assert me["global_kill_switch_engaged"] is True
    assert_problem(
        setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin),
        409, "CONFLICT",
    )  # fmt: skip

    async def audit(session: AsyncSession) -> list[dict[str, Any]]:
        rows = await session.execute(
            select(AuditLog.event_type, AuditLog.actor_id, AuditLog.data)
            .where(
                AuditLog.tenant_id == setup.world.tenant_id,
                AuditLog.event_type.in_(("killswitch.engaged", "killswitch.released")),
            )
            # Insertion order. Without ORDER BY, PostgreSQL may return the rows in any order
            # (the sealer updates them in place), which made this test flaky in CI.
            .order_by(AuditLog.id)
        )
        return [{"type": t, "actor": a, "data": d} for t, a, d in rows.all()]

    released = setup.client.post(
        "/v1/kill-switch/global/release", json={"reason": "incident closed"}, headers=setup.admin
    )
    assert released.json()["global_engaged"] is False
    assert propose(setup, second).status_code in (200, 202)
    assert (
        setup.client.get("/v1/agents/me", headers=first).json()["global_kill_switch_engaged"]
        is False
    )
    entries = run_db(audit)
    assert [e["type"] for e in entries] == ["killswitch.engaged", "killswitch.released"]
    assert entries[0]["actor"] == setup.world.users["superadmin"].user_id
    assert entries[0]["data"]["reason"] == STOP["reason"]
    del first_id


def test_global_stop_cache_is_set_and_cleared(setup: Setup) -> None:
    setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin)

    async def cached() -> str | None:
        redis = create_redis(settings_for_test())
        try:
            value = await redis.get(cache_key(setup.world.tenant_id))
            return None if value is None else str(value)
        finally:
            await redis.aclose()

    assert asyncio.run(cached()) == "1"
    setup.client.post(
        "/v1/kill-switch/global/release", json={"reason": "done"}, headers=setup.admin
    )
    assert asyncio.run(cached()) == "0"


def test_global_stop_revokes_unexpired_tokens(setup: Setup) -> None:
    setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin)

    async def open_tokens(session: AsyncSession) -> int:
        rows = await session.scalars(
            select(ExecutionToken.jti).where(
                ExecutionToken.tenant_id == setup.world.tenant_id,
                ExecutionToken.revoked_at.is_(None),
                ExecutionToken.expires_at > datetime.now(UTC),
            )
        )
        return len(list(rows))

    assert run_db(open_tokens) == 0


# ------------------------------------------------------------------ push channel (11.9)


def test_control_stream_pushes_the_suspension(setup: Setup) -> None:
    agent_id, token = agent(setup)
    suspend(setup, agent_id, "pushed")
    settings = settings_for_test()

    async def relay() -> None:
        engine = create_engine(settings)
        redis = create_redis(settings)
        try:
            for _ in range(20):
                await publish_pending(create_session_factory(engine), redis)
                if await redis.xlen(f"agent:{agent_id}:control"):
                    return
                await asyncio.sleep(0.05)
        finally:
            await redis.aclose()
            await engine.dispose()

    started = time.monotonic()
    asyncio.run(relay())
    events: list[dict[str, Any]] = []
    with setup.client.stream(
        "GET", "/v1/agents/me/control-stream", headers={**token, "Last-Event-ID": "0-0"}
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
            if {e["type"] for e in events} >= {"agent.status_changed", "killswitch.changed"}:
                break
    assert time.monotonic() - started < 2.0  # push path inside the time-to-effect target
    status = next(e for e in events if e["type"] == "agent.status_changed")
    assert status["data"]["status"] == "suspended"
    kill = next(e for e in events if e["type"] == "killswitch.changed")
    assert kill["data"] == {"scope": "agent", "agent_id": agent_id, "engaged": True,
                            "reason": "pushed",
                            "changed_by": setup.world.users["superadmin"].user_id}  # fmt: skip
    assert all(e["id"].count("-") == 1 for e in events)


# ------------------------------------------------------------------ execution time (11.5, 11.8)


class SlowExecutor:
    types = frozenset({"file_read"})

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def execute(self, context: ExecutionContext) -> Outcome:
        self.started.set()
        await asyncio.sleep(30)
        raise AssertionError("should have been cancelled")


def prepared(s: Setup) -> Prepared:
    """An allowed action in ``executing`` (the helper from the gateway tests)."""
    from .test_gateway import prepared_action

    return prepared_action(s)  # type: ignore[arg-type]


def test_gateway_refuses_while_the_global_stop_is_engaged(setup: Setup, tmp_path: Any) -> None:
    p, signer = prepared(setup), setup.signer
    token = issue(setup, p)  # type: ignore[arg-type]
    setup.client.post("/v1/kill-switch/global/engage", json=STOP, headers=setup.admin)

    async def run() -> Any:
        settings = gateway_settings(tmp_path)
        engine = create_async_engine(settings.database_url.get_secret_value())
        try:
            gw = Gateway(settings, create_session_factory(engine),
                         public_keys_from_jwks(signer.jwks()))  # fmt: skip
            return await gw.execute(p.action_id, token)
        finally:
            await engine.dispose()

    with pytest.raises(GatewayRejected, match=r"revoked|kill switch"):
        asyncio.run(run())


def test_running_execution_is_cancelled(setup: Setup, tmp_path: Any) -> None:
    p, signer = prepared(setup), setup.signer
    token = issue(setup, p)  # type: ignore[arg-type]

    async def run() -> tuple[Outcome, int]:
        settings = gateway_settings(tmp_path)
        engine = create_async_engine(settings.database_url.get_secret_value())
        slow = SlowExecutor()
        try:
            gw = Gateway(settings, create_session_factory(engine),
                         public_keys_from_jwks(signer.jwks()), executors=[slow])  # fmt: skip
            task = asyncio.create_task(gw.execute(p.action_id, token))
            await asyncio.wait_for(slow.started.wait(), 10)
            count = gw.cancel(p.tenant_id, [p.agent_id])
            return await asyncio.wait_for(task, 10), count
        finally:
            await engine.dispose()

    outcome, count = asyncio.run(run())
    assert count == 1
    assert (outcome.status, outcome.error_code) == ("cancelled", "CANCELLED_BY_KILL_SWITCH")


def test_cancel_requests_are_signed(setup: Setup) -> None:
    signer = setup.signer
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"cancelled": 2})

    async def run() -> int:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            runner = GatewayRunner(signer, "http://gateway.internal", 5, client)
            return await cancel_in_flight(runner, "ten_1", ["agt_1"])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == 2
    keys = public_keys_from_jwks(signer.jwks())
    assert verify_control_token(seen[0]["token"], keys) == ("ten_1", ["agt_1"])
    other = ExecutionTokenSigner("another-master-secret-0123456789xx")
    with pytest.raises(TokenRejected):
        verify_control_token(seen[0]["token"], public_keys_from_jwks(other.jwks()))
