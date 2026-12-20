"""Action intake, lifecycle, admin views and live events against PostgreSQL and Redis (Phase 5).

The tests plug in fake evaluators to exercise each path. With no usable evaluator every
action is blocked (``GOVERNANCE_ERROR``). The real decision engine (Phase 8) is tested in
test_decisions.py.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.evaluation import Decision, EvaluationRequest, UnavailableEvaluator
from reinly_server.actions.models import Action
from reinly_server.agents.service import AgentService
from reinly_server.audit.models import AuditLog
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.ids import new_id
from reinly_server.core.redis_client import create_redis
from reinly_server.core.security import ApiKeyHasher
from reinly_server.events.models import OutboxEvent
from reinly_server.events.service import publish_pending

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


class FixedEvaluator:
    def __init__(self, decision: Decision | None = None, *, delay_s: float = 0, fail: bool = False):
        self.decision, self.delay_s, self.fail = decision, delay_s, fail
        self.requests: list[EvaluationRequest] = []

    async def evaluate(self, request: EvaluationRequest) -> Decision:
        self.requests.append(request)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail or self.decision is None:
            raise RuntimeError("engine exploded")
        return self.decision


ALLOW = Decision(outcome="allow", category="LOW", risk_score=10)
REVIEW = Decision(
    outcome="require_approval",
    category="MEDIUM",
    risk_score=55,
    matched_rules=[
        {
            "policy": "p",
            "policy_version": 1,
            "rule_id": "scope.recursive",
            "effect": "require_approval",
            "enforcement": "enforce",
        }
    ],
)
DENY = Decision(
    outcome="deny", category="PROHIBITED", risk_score=90, reason_code="POLICY_DENIED", message="no"
)


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    agent_id: str
    api_key: str
    token: dict[str, str]


def file_action(path: str = "src/app.py", **context: Any) -> dict[str, Any]:
    action: dict[str, Any] = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }
    if context:
        action["context"] = context
    return action


def new_agent(client: TestClient, world: World, admin: dict[str, str]) -> tuple[str, str, str]:
    response = client.post("/v1/agents", json={"name": world.name()}, headers=admin)
    assert response.status_code == 201, response.text
    body = response.json()
    key = body["api_key"]["api_key"]
    token = client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return body["agent"]["agent_id"], key, token


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    with api_client() as client:
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        agent_id, key, token = new_agent(client, world, admin)
        yield Setup(client, world, admin, agent_id, key, bearer(token))


def propose(s: Setup, action: dict[str, Any] | None = None, **envelope: Any) -> Any:
    return s.client.post(
        "/v1/actions", json={"action": action or file_action(), **envelope}, headers=s.token
    )


def audit_for(subject_id: str) -> list[str]:
    async def work(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == subject_id)
            .order_by(AuditLog.id)
        )
        return list(rows.all())

    return run_db(work)


def outbox_for(action_id: str) -> list[tuple[str, str]]:
    async def work(session: AsyncSession) -> list[tuple[str, str]]:
        rows = await session.execute(
            select(OutboxEvent.stream, OutboxEvent.event_type)
            .where(OutboxEvent.payload["data"]["action_id"].astext == action_id)
            .order_by(OutboxEvent.id)
        )
        return [(str(a), str(b)) for a, b in rows.all()]

    return run_db(work)


def action_count(agent_id: str) -> int:
    async def work(session: AsyncSession) -> int:
        return int(
            await session.scalar(
                select(func.count()).select_from(Action).where(Action.agent_id == agent_id)
            )
            or 0
        )

    return run_db(work)


# ------------------------------------------------------------------ fail closed by default


def test_without_a_decision_engine_every_action_is_blocked(setup: Setup) -> None:
    # Phase 8 made the decision engine the default, so "no engine" is now set explicitly.
    setup.client.app.state.container.evaluator = UnavailableEvaluator()  # type: ignore[attr-defined]
    response = propose(setup)
    assert response.status_code == 200, response.text
    assert_matches("ActionStatus", response)
    body = response.json()
    assert body["status"] == "blocked"
    assert body["reason_code"] == "GOVERNANCE_ERROR"
    assert body["decision"] is None
    assert body["action_hash"].startswith("sha256:")
    assert audit_for(body["action_id"]) == [
        "action.proposed",
        "action.status_changed",
        "action.evaluation_failed",
        "action.status_changed",
    ]
    events = outbox_for(body["action_id"])
    feed = f"tenant:{setup.world.tenant_id}:feed"
    assert (feed, "action.proposed") in events
    assert (feed, "action.completed") in events
    assert (f"agent:{setup.agent_id}:control", "action.completed") in events


@pytest.mark.parametrize("mode", ["fail", "slow"])
def test_evaluator_errors_and_timeouts_block(setup: Setup, mode: str) -> None:
    container = setup.client.app.state.container  # type: ignore[attr-defined]
    container.evaluator = (
        FixedEvaluator(fail=True) if mode == "fail" else FixedEvaluator(ALLOW, delay_s=5)
    )
    container.settings = container.settings.model_copy(update={"evaluation_timeout_ms": 200})
    body = propose(setup).json()
    assert body["status"] == "blocked"
    assert body["reason_code"] == "GOVERNANCE_ERROR"


# ------------------------------------------------------------------ validation


def test_malformed_actions_are_refused_and_not_stored(setup: Setup) -> None:
    before = action_count(setup.agent_id)
    cases: list[dict[str, Any]] = [
        {"action": file_action("../../etc/passwd")},
        {"action": file_action("/etc/passwd")},
        {"action": {"schema_version": "1.0", "type": "file_read"}},
        {
            "action": {
                "schema_version": "1.0",
                "type": "api_call",
                "target": {"kind": "http", "url": "https://api.example.com/x"},
                "parameters": {"method": "GET", "headers": {"Authorization": "x"}},
            }
        },
        {
            "action": {
                "schema_version": "1.0",
                "type": "api_call",
                "target": {"kind": "http", "url": "https://user:pw@api.example.com/x"},
                "parameters": {"method": "GET"},
            }
        },
        {"action": file_action(), "unknown": True},
        {"action": file_action(), "idempotency_key": "short"},
        {"action": file_action(parent_action_id=new_id("act"))},
    ]
    for body in cases:
        response = setup.client.post("/v1/actions", json=body, headers=setup.token)
        assert_problem(response, 422, "VALIDATION_ERROR")
        assert response.json().get("errors"), body
    huge = {
        "schema_version": "1.0",
        "type": "terminal_exec",
        "target": {"kind": "terminal", "sandbox": "default"},
        "parameters": {"argv": ["cat"], "stdin": "x" * 1_048_576, "env": {"A": "y" * 4000}},
    }
    assert_problem(propose(setup, huge), 413, "ACTION_TOO_LARGE")
    assert action_count(setup.agent_id) == before


def test_needs_an_agent_token(setup: Setup) -> None:
    for headers in ({}, setup.admin, bearer(setup.api_key)):
        response = setup.client.post("/v1/actions", json={"action": file_action()}, headers=headers)
        assert_problem(response, 401, "AUTH_INVALID_CREDENTIALS")


# ------------------------------------------------------------------ idempotency


def test_idempotency_keys(setup: Setup) -> None:
    first = propose(setup, idempotency_key="retry-key-0001").json()
    again = propose(setup, idempotency_key="retry-key-0001").json()
    assert again["action_id"] == first["action_id"]
    assert again["status"] == first["status"]
    equivalent = file_action("./src//app.py", session_id="other-session")
    assert (
        propose(setup, equivalent, idempotency_key="retry-key-0001").json()["action_id"]
        == (first["action_id"])
    )
    conflict = propose(setup, file_action("other.py"), idempotency_key="retry-key-0001")
    assert_problem(conflict, 409, "IDEMPOTENCY_CONFLICT")
    assert conflict.json()["action_id"] == first["action_id"]
    assert action_count(setup.agent_id) == 1


# ------------------------------------------------------------------ kill check


def test_suspended_agent_is_logged_then_blocked(setup: Setup) -> None:
    settings = settings_for_test()
    user = setup.world.users["superadmin"]
    admin = AdminPrincipal(user.user_id, setup.world.tenant_id, "superadmin", "n/a")

    async def suspend(session: AsyncSession) -> None:
        service = AgentService(session, ApiKeyHasher(settings.secret_key.get_secret_value()))
        await service.suspend(admin, setup.agent_id, "integration test")

    run_db(suspend, settings)
    response = propose(setup)
    assert_problem(response, 403, "AGENT_SUSPENDED")
    action_id = response.json()["action_id"]
    assert audit_for(action_id) == ["action.proposed", "action.status_changed"]

    async def status(session: AsyncSession) -> tuple[str, str | None]:
        action = await session.get(Action, action_id)
        assert action is not None
        return action.status, action.reason_code

    assert run_db(status) == ("blocked", "AGENT_SUSPENDED")


# ------------------------------------------------------------------ decisions and lifecycle


def test_denied_action_records_the_decision(setup: Setup) -> None:
    setup.client.app.state.container.evaluator = FixedEvaluator(DENY)  # type: ignore[attr-defined]
    response = propose(setup)
    assert response.status_code == 200
    assert_matches("ActionStatus", response)
    body = response.json()
    assert (body["status"], body["reason_code"]) == ("blocked", "POLICY_DENIED")
    assert body["decision"]["category"] == "PROHIBITED"
    assert "action.decided" in audit_for(body["action_id"])
    assert ("tenant:" + setup.world.tenant_id + ":feed", "action.decided") in outbox_for(
        body["action_id"]
    )


def test_pending_approval_then_cancel(setup: Setup) -> None:
    evaluator = FixedEvaluator(REVIEW)
    setup.client.app.state.container.evaluator = evaluator  # type: ignore[attr-defined]
    response = propose(setup, file_action(delegation_chain=[setup.agent_id]))
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "pending_approval"
    assert body["decision"]["matched_rules"][0]["rule_id"] == "scope.recursive"
    assert evaluator.requests[0].delegation_chain == (setup.agent_id,)
    url = f"/v1/actions/{body['action_id']}"
    status = setup.client.get(url, headers=setup.token)
    assert status.status_code == 200
    assert_matches("ActionStatus", status)
    assert status.json()["decision"]["outcome"] == "require_approval"

    cancelled = setup.client.post(f"{url}/cancel", headers=setup.token)
    assert cancelled.status_code == 200
    assert (cancelled.json()["status"], cancelled.json()["reason_code"]) == (
        "cancelled",
        "CANCELLED_BY_AGENT",
    )
    assert setup.client.post(f"{url}/cancel", headers=setup.token).json()["status"] == "cancelled"
    assert_problem(
        setup.client.post(f"{url}/result", json=_result(), headers=setup.token),
        409,
        "ACTION_NOT_EXECUTABLE",
    )


def _result(status: str = "succeeded", **extra: Any) -> dict[str, Any]:
    start = datetime.now(UTC) - timedelta(seconds=2)
    return {
        "status": status,
        "started_at": start.isoformat(),
        "finished_at": (start + timedelta(milliseconds=1500)).isoformat(),
        **extra,
    }


@pytest.mark.parametrize(
    ("reported", "final", "reason"),
    [
        ("succeeded", "succeeded", None),
        ("failed", "failed", "EXECUTION_FAILED"),
        ("timeout", "failed", "EXECUTION_TIMEOUT"),
        ("cancelled", "cancelled", "CANCELLED_BY_AGENT"),
    ],
)
def test_advisory_result_is_recorded(setup: Setup, reported: str, final: str, reason: str) -> None:
    setup.client.app.state.container.evaluator = FixedEvaluator(ALLOW)  # type: ignore[attr-defined]
    body = propose(setup, enforcement="advisory").json()
    assert body["status"] == "approved"
    url = f"/v1/actions/{body['action_id']}/result"
    secret = "ghp_" + "a" * 36
    response = setup.client.post(
        url, json=_result(reported, exit_code=0, summary=f"done with {secret}"), headers=setup.token
    )
    assert response.status_code == 200, response.text
    assert_matches("ActionStatus", response)
    out = response.json()
    assert (out["status"], out["reason_code"]) == (final, reason)
    assert out["result"]["source"] == "agent"
    assert out["result"]["duration_ms"] == 1500
    assert_problem(
        setup.client.post(url, json=_result(), headers=setup.token), 409, "ACTION_NOT_EXECUTABLE"
    )
    events = audit_for(body["action_id"])
    assert "action.executed" in events
    assert secret not in json.dumps(_audit_data(body["action_id"], "action.executed"))


def _audit_data(subject_id: str, event_type: str) -> dict[str, Any]:
    async def work(session: AsyncSession) -> dict[str, Any]:
        data = await session.scalar(
            select(AuditLog.data).where(
                AuditLog.subject_id == subject_id, AuditLog.event_type == event_type
            )
        )
        return dict(data or {})

    return run_db(work)


def test_gateway_actions_cannot_report_results(setup: Setup) -> None:
    setup.client.app.state.container.evaluator = FixedEvaluator(ALLOW)  # type: ignore[attr-defined]
    body = propose(setup).json()
    assert body["status"] == "approved"
    response = setup.client.post(
        f"/v1/actions/{body['action_id']}/result", json=_result(), headers=setup.token
    )
    assert_problem(response, 409, "ACTION_NOT_EXECUTABLE")
    bad = _result()
    bad["finished_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert_problem(
        setup.client.post(f"/v1/actions/{body['action_id']}/result", json=bad, headers=setup.token),
        422,
        "VALIDATION_ERROR",
    )


def test_database_refuses_illegal_transitions(setup: Setup) -> None:
    action_id = propose(setup).json()["action_id"]  # blocked
    for statement in (
        "UPDATE reinly.actions SET status = 'approved' WHERE id = :id",
        "UPDATE reinly.actions SET action_hash = 'sha256:' || repeat('0', 64) WHERE id = :id",
    ):

        async def work(session: AsyncSession, sql: str = statement) -> None:
            await session.execute(text(sql), {"id": action_id})

        with pytest.raises(DBAPIError, match=r"illegal action status|immutable"):
            run_db(work)


# ------------------------------------------------------------------ reading actions


def test_agents_only_see_their_own_actions(setup: Setup) -> None:
    action_id = propose(setup).json()["action_id"]
    _, _, other_token = new_agent(setup.client, setup.world, setup.admin)
    assert_problem(
        setup.client.get(f"/v1/actions/{action_id}", headers=bearer(other_token)), 404, "NOT_FOUND"
    )
    assert_problem(
        setup.client.post(f"/v1/actions/{action_id}/cancel", headers=bearer(other_token)),
        404,
        "NOT_FOUND",
    )
    assert setup.client.get(f"/v1/actions/{action_id}", headers=setup.token).status_code == 200
    assert_problem(
        setup.client.get(f"/v1/actions/{action_id}", headers=bearer("x.y.z")),
        401,
        "AUTH_INVALID_CREDENTIALS",
    )


def test_admin_detail_and_list(setup: Setup) -> None:
    first = propose(setup, file_action("a.py", session_id="s-1")).json()["action_id"]
    second = propose(setup, file_action("b.py", session_id="s-2")).json()["action_id"]
    detail = setup.client.get(f"/v1/actions/{first}", headers=setup.admin)
    assert detail.status_code == 200, detail.text
    assert_matches("ActionDetail", detail)
    body = detail.json()
    assert body["canonical_action"]["target"]["path"] == "a.py"
    assert body["context"]["session_id"] == "s-1"
    assert body["timeline"][0]["event_type"] == "action.proposed"

    page = setup.client.get("/v1/actions", params={"limit": 1}, headers=setup.admin)
    assert page.status_code == 200
    assert_matches("ActionSummaryPage", page)
    assert [a["action_id"] for a in page.json()["items"]] == [second]  # newest first
    rest = setup.client.get(
        "/v1/actions",
        params={"limit": 1, "cursor": page.json()["next_cursor"]},
        headers=setup.admin,
    )
    assert [a["action_id"] for a in rest.json()["items"]] == [first]

    def ids(**params: Any) -> list[str]:
        response = setup.client.get("/v1/actions", params=params, headers=setup.admin)
        assert response.status_code == 200, response.text
        return [a["action_id"] for a in response.json()["items"]]

    assert ids(session_id="s-2") == [second]
    assert ids(q="a.py") == [first]
    assert set(ids(status="blocked,pending_approval")) == {first, second}
    assert ids(status="succeeded") == []
    assert set(ids(type="file_read", agent_id=setup.agent_id)) == {first, second}
    assert ids(category="HIGH") == []
    assert ids(**{"from": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}) == []
    assert_problem(
        setup.client.get("/v1/actions", params={"status": "nonsense"}, headers=setup.admin),
        422,
        "VALIDATION_ERROR",
    )
    auditor = bearer(login(setup.client, setup.world.users["auditor"])["access_token"])
    assert setup.client.get("/v1/actions", headers=auditor).status_code == 200


def test_long_poll_returns_when_nothing_changes(setup: Setup) -> None:
    setup.client.app.state.container.evaluator = FixedEvaluator(REVIEW)  # type: ignore[attr-defined]
    action_id = propose(setup).json()["action_id"]
    started = datetime.now(UTC)
    response = setup.client.get(
        f"/v1/actions/{action_id}", params={"wait_seconds": 1}, headers=setup.token
    )
    assert response.json()["status"] == "pending_approval"
    assert (datetime.now(UTC) - started).total_seconds() >= 0.9


# ------------------------------------------------------------------ live events


def test_outbox_relay_publishes_to_redis_streams(setup: Setup) -> None:
    action_id = propose(setup).json()["action_id"]
    settings = settings_for_test()

    async def relay_and_read() -> list[dict[str, Any]]:
        engine = create_engine(settings)
        redis = create_redis(settings)
        try:
            for _ in range(50):  # the app's own relay may be publishing too
                await publish_pending(create_session_factory(engine), redis)
                entries = await redis.xrange(f"tenant:{setup.world.tenant_id}:feed")
                found = [json.loads(fields["event"]) for _, fields in entries]
                mine = [e for e in found if e["data"].get("action_id") == action_id]
                if any(e["type"] == "action.completed" for e in mine):
                    return found
                await asyncio.sleep(0.1)
            return []
        finally:
            await redis.aclose()
            await engine.dispose()

    events = asyncio.run(relay_and_read())
    mine = [e for e in events if e["data"].get("action_id") == action_id]
    assert mine[0]["type"] == "action.proposed"
    assert mine[-1]["type"] == "action.completed"
    for event in mine:
        assert event["tenant_id"] == setup.world.tenant_id
        assert "parameters" not in json.dumps(event)  # privacy rule: no parameters in events
