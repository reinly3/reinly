"""Approvals end to end against PostgreSQL and Redis (Phase 9: 9.2-9.16)."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.approvals.notify import notify_pending
from reinly_server.approvals.service import ApprovalNotUsableError, ApprovalService
from reinly_server.audit.models import AuditLog
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis
from reinly_server.events.models import OutboxEvent
from reinly_server.risk.config import default_content
from reinly_server.workers import sweep_approvals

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
    with api_client() as client:

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("approver"), headers("auditor"))


def agent(s: Setup, **body: Any) -> tuple[str, dict[str, str]]:
    body.setdefault("roles", ["developer"])
    response = s.client.post("/v1/agents", json={"name": s.world.name(), **body}, headers=s.admin)
    assert response.status_code == 201, response.text
    created = response.json()
    token = s.client.post("/v1/auth/token", headers=bearer(created["api_key"]["api_key"])).json()[
        "access_token"
    ]
    return created["agent"]["agent_id"], bearer(token)


def read(path: str = "src/app.py") -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }


def set_base(s: Setup, points: int) -> None:
    """Make every file_read MEDIUM (40) or HIGH (80) by raising its base points."""
    current = s.client.get("/v1/risk/config", headers=s.admin).json()["version"]
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = points
    response = s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "test"},
        headers={**s.admin, "If-Match": f'"{current}"'},
    )
    assert response.status_code == 200, response.text


def propose(
    s: Setup, token: dict[str, str], action: dict[str, Any] | None = None, **env: Any
) -> Any:
    response = s.client.post("/v1/actions", json={"action": action or read(), **env}, headers=token)
    assert response.status_code in (200, 202), response.text
    assert_matches("ActionStatus", response)
    return response.json()


def pending(
    s: Setup, points: int = 40, **agent_body: Any
) -> tuple[str, dict[str, str], dict[str, Any]]:
    set_base(s, points)
    agent_id, token = agent(s, **agent_body)
    body = propose(s, token, enforcement=agent_body.get("enforcement_mode", "gateway"))
    assert body["status"] == "pending_approval", body
    return agent_id, token, body


def vote(s: Setup, approval_id: str, verdict: str, headers: dict[str, str], **body: Any) -> Any:
    return s.client.post(
        f"/v1/approvals/{approval_id}/{verdict}",
        json={"reason": "looks fine to me", **body},
        headers=headers,
    )


def action_row(action_id: str) -> tuple[str, str | None]:
    async def work(session: AsyncSession) -> tuple[str, str | None]:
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


def consume(action_id: str) -> Approval:
    async def work(session: AsyncSession) -> Approval:
        action = await session.scalar(
            select(Action).where(Action.id == action_id).with_for_update()
        )
        assert action is not None
        approval = await ApprovalService(session).consume(action)
        session.expunge(approval)
        return approval

    return run_db(work)


def sweep() -> int:
    async def inner() -> int:
        engine = create_engine(settings_for_test())
        try:
            return await sweep_approvals(create_session_factory(engine))
        finally:
            await engine.dispose()

    return asyncio.run(inner())


# ------------------------------------------------------------------ creation and reading


def test_medium_risk_creates_a_bound_approval(setup: Setup) -> None:
    agent_id, _, body = pending(setup)
    summary = body["approval"]
    assert summary["status"] == "pending"
    assert (summary["flagged"], summary["required_approvals"], summary["approvals_received"]) == (
        False, 1, 0,
    )  # fmt: skip
    approval_id = summary["approval_id"]

    listing = setup.client.get("/v1/approvals", headers=setup.approver)
    assert listing.status_code == 200, listing.text
    assert_matches("ApprovalPage", listing)
    (item,) = [i for i in listing.json()["items"] if i["approval_id"] == approval_id]
    assert (item["category"], item["agent_id"]) == ("MEDIUM", agent_id)

    detail = setup.client.get(f"/v1/approvals/{approval_id}", headers=setup.approver)
    assert_matches("ApprovalDetail", detail)
    detail_body = detail.json()
    assert detail_body["action_hash"] == body["action_hash"]
    assert detail_body["canonical_action"]["target"]["path"] == "src/app.py"
    assert detail_body["confirmation_hint"] == body["action_hash"][7:15]
    assert detail_body["you_can_decide"] is True
    assert (
        setup.client.get(f"/v1/approvals/{approval_id}", headers=setup.auditor).json()[
            "you_can_decide"
        ]
        is False
    )

    async def stored(session: AsyncSession) -> tuple[int, str]:
        row = await session.scalar(select(Approval).where(Approval.id == approval_id))
        assert row is not None
        return len(row.nonce), row.action_hash

    assert run_db(stored) == (16, body["action_hash"])
    filtered = setup.client.get(
        "/v1/approvals", params={"flagged": "true", "agent_id": agent_id}, headers=setup.approver
    )
    assert filtered.json()["items"] == []


# ------------------------------------------------------------------ voting


def test_approve_moves_the_action_to_approved_and_notifies_the_agent(setup: Setup) -> None:
    agent_id, token, body = pending(setup)
    approval_id = body["approval"]["approval_id"]
    response = vote(setup, approval_id, "approve", setup.approver)
    assert response.status_code == 200, response.text
    assert_matches("ApprovalDetail", response)
    assert response.json()["status"] == "approved"
    status = setup.client.get(f"/v1/actions/{body['action_id']}", headers=token).json()
    assert status["status"] == "approved"
    assert status["approval"]["status"] == "approved"
    assert status["approval"]["approvals_received"] == 1

    async def trail(session: AsyncSession) -> tuple[list[str], list[tuple[str, str]]]:
        audits = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == approval_id)
            .order_by(AuditLog.id)
        )
        events = await session.execute(
            select(OutboxEvent.stream, OutboxEvent.event_type).where(
                OutboxEvent.payload["data"]["approval_id"].astext == approval_id
            )
        )
        return list(audits), [(str(a), str(b)) for a, b in events.all()]

    audits, events = run_db(trail)
    assert audits == ["approval.requested", "approval.decided"]
    assert (f"tenant:{setup.world.tenant_id}:feed", "approval.requested") in events
    assert (f"agent:{agent_id}:control", "approval.decided") in events


def test_reject_rejects_the_action_with_the_reason(setup: Setup) -> None:
    _, token, body = pending(setup)
    approval_id = body["approval"]["approval_id"]
    response = vote(setup, approval_id, "reject", setup.approver, reason="not during the freeze")
    assert response.json()["status"] == "rejected"
    status = setup.client.get(f"/v1/actions/{body['action_id']}", headers=token).json()
    assert (status["status"], status["reason_code"]) == ("rejected", "APPROVAL_REJECTED")
    assert status["approval"]["reason"] == "not during the freeze"


def test_double_decisions_and_wrong_roles_are_refused(setup: Setup) -> None:
    _, _, body = pending(setup)
    approval_id = body["approval"]["approval_id"]
    assert_problem(vote(setup, approval_id, "approve", setup.auditor), 403, "FORBIDDEN")
    assert vote(setup, approval_id, "approve", setup.approver).status_code == 200
    assert_problem(vote(setup, approval_id, "reject", setup.admin), 409, "APPROVAL_ALREADY_DECIDED")
    assert_problem(
        vote(setup, approval_id, "approve", setup.approver), 409, "APPROVAL_ALREADY_DECIDED"
    )
    short = setup.client.post(
        f"/v1/approvals/{approval_id}/approve", json={"reason": "x"}, headers=setup.admin
    )
    assert_problem(short, 422, "VALIDATION_ERROR")


def test_flagged_approval_needs_confirmation_and_no_owner(setup: Setup) -> None:
    _, _, body = pending(setup, points=80)
    summary = body["approval"]
    assert summary["flagged"] is True
    approval_id = summary["approval_id"]
    # the superadmin created (and owns) the agent; flagged approvals forbid the owner
    assert_problem(
        vote(setup, approval_id, "approve", setup.admin, confirmation=body["action_hash"][7:15]),
        403,
        "APPROVAL_SELF_FORBIDDEN",
    )
    assert_problem(
        vote(setup, approval_id, "approve", setup.approver),
        422,
        "APPROVAL_CONFIRMATION_MISMATCH",
    )
    assert_problem(
        vote(setup, approval_id, "approve", setup.approver, confirmation="deadbeef"),
        422,
        "APPROVAL_CONFIRMATION_MISMATCH",
    )
    ok = vote(setup, approval_id, "approve", setup.approver, confirmation=body["action_hash"][7:15])
    assert ok.json()["status"] == "approved", ok.text


def test_two_approvers_when_the_policy_asks(setup: Setup) -> None:
    policy = yaml.safe_dump(
        {
            "apiVersion": "reinly.dev/v1",
            "kind": "Policy",
            "metadata": {"name": "two-person-reads"},
            "spec": {
                "rules": [
                    {
                        "id": "two-people",
                        "effect": "require_approval",
                        "actions": ["file_read"],
                        "match": {"resources": ["file:workspace:vault/**"]},
                        "approval": {"min_approvers": 2},
                    }
                ]
            },
        }
    )
    created = setup.client.post("/v1/policies", json={"source_yaml": policy}, headers=setup.admin)
    assert created.status_code == 201, created.text
    _, token = agent(setup)
    body = propose(setup, token, read("vault/notes.txt"))
    assert body["status"] == "pending_approval"
    approval_id = body["approval"]["approval_id"]
    assert body["approval"]["required_approvals"] == 2
    first = vote(setup, approval_id, "approve", setup.approver)
    assert first.json()["status"] == "pending"
    assert first.json()["approvals_received"] == 1
    second = vote(setup, approval_id, "approve", setup.admin)
    assert second.json()["status"] == "approved", second.text


# ------------------------------------------------------------------ expiry, suspension, cancel


def test_expired_approvals_reject_the_action(setup: Setup) -> None:
    _, _, body = pending(setup)
    approval_id = body["approval"]["approval_id"]

    async def backdate(session: AsyncSession) -> None:
        await session.execute(
            update(Approval)
            .where(Approval.id == approval_id)
            .values(
                created_at=datetime.now(UTC) - timedelta(hours=2),
                expires_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )

    run_db(backdate)
    assert sweep() >= 1
    assert approval_status(approval_id) == "expired"
    assert action_row(body["action_id"]) == ("rejected", "APPROVAL_EXPIRED")
    assert_problem(
        vote(setup, approval_id, "approve", setup.approver), 409, "APPROVAL_ALREADY_DECIDED"
    )


def test_pending_approvals_of_a_suspended_agent_are_rejected(setup: Setup) -> None:
    agent_id, _, body = pending(setup)

    async def suspend(session: AsyncSession) -> None:
        await session.execute(update(Agent).where(Agent.id == agent_id).values(status="suspended"))

    run_db(suspend)
    sweep()
    assert approval_status(body["approval"]["approval_id"]) == "rejected"
    assert action_row(body["action_id"]) == ("rejected", "AGENT_SUSPENDED")


def test_cancelling_the_action_cancels_the_approval(setup: Setup) -> None:
    _, token, body = pending(setup)
    cancelled = setup.client.post(f"/v1/actions/{body['action_id']}/cancel", headers=token)
    assert cancelled.json()["status"] == "cancelled"
    assert approval_status(body["approval"]["approval_id"]) == "cancelled"


# ------------------------------------------------------------------ using an approval (9.10)


def approved(s: Setup, **agent_body: Any) -> tuple[str, dict[str, str], dict[str, Any]]:
    agent_id, token, body = pending(s, **agent_body)
    response = vote(s, body["approval"]["approval_id"], "approve", s.approver)
    assert response.json()["status"] == "approved", response.text
    return agent_id, token, body


def test_an_approval_is_used_once(setup: Setup) -> None:
    _, _, body = approved(setup)
    first = consume(body["action_id"])
    assert first.status == "consumed"
    assert first.consumed_at is not None
    with pytest.raises(ApprovalNotUsableError, match="consumed"):
        consume(body["action_id"])


def test_a_payload_changed_after_approval_is_refused(setup: Setup) -> None:
    _, token, body = approved(setup)

    tamper_sql = text(
        "UPDATE reinly.actions SET canonical_action = jsonb_set(canonical_action, "
        "'{target,path}', '\"etc/shadow\"') WHERE id = :id"
    )

    async def tamper(session: AsyncSession) -> None:
        await session.execute(tamper_sql, {"id": body["action_id"]})

    # First line of defence: the database refuses to change a stored action.
    with pytest.raises(DBAPIError, match="immutable action fields"):
        run_db(tamper)

    async def tamper_as_superuser(session: AsyncSession) -> None:
        # Simulates someone with database superuser rights skipping the trigger.
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(tamper_sql, {"id": body["action_id"]})

    run_db(tamper_as_superuser)
    with pytest.raises(ApprovalNotUsableError, match="no longer matches"):
        consume(body["action_id"])
    executed = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert_problem(executed, 409, "ACTION_NOT_EXECUTABLE")
    assert approval_status(body["approval"]["approval_id"]) == "approved"  # never consumed


def test_an_approval_after_suspension_or_expiry_is_refused(setup: Setup) -> None:
    agent_id, _, body = approved(setup)

    async def suspend(session: AsyncSession) -> None:
        await session.execute(update(Agent).where(Agent.id == agent_id).values(status="suspended"))

    run_db(suspend)
    with pytest.raises(ApprovalNotUsableError, match="suspended"):
        consume(body["action_id"])

    _, _, other = approved(setup)

    async def backdate(session: AsyncSession) -> None:
        await session.execute(
            update(Approval)
            .where(Approval.id == other["approval"]["approval_id"])
            .values(
                created_at=datetime.now(UTC) - timedelta(hours=2),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )

    run_db(backdate)
    with pytest.raises(ApprovalNotUsableError):
        consume(other["action_id"])
    sweep()
    assert action_row(other["action_id"]) == ("rejected", "APPROVAL_EXPIRED")


def test_another_agent_cannot_use_the_approval(setup: Setup) -> None:
    _, _, body = approved(setup)
    _, other_token = agent(setup)
    response = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=other_token)
    assert_problem(response, 404, "NOT_FOUND")


def test_execute_without_a_gateway_fails_closed_and_keeps_the_approval(setup: Setup) -> None:
    _, token, body = approved(setup)
    response = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert_problem(response, 503, "GOVERNANCE_UNAVAILABLE")
    assert approval_status(body["approval"]["approval_id"]) == "approved"
    assert action_row(body["action_id"])[0] == "approved"


def test_advisory_result_uses_the_approval(setup: Setup) -> None:
    _, token, body = approved(setup, enforcement_mode="advisory", max_advisory_category="HIGH")
    now = datetime.now(UTC)
    result = {
        "status": "succeeded",
        "started_at": (now - timedelta(seconds=1)).isoformat(),
        "finished_at": now.isoformat(),
        "summary": "read it",
    }
    url = f"/v1/actions/{body['action_id']}/result"
    first = setup.client.post(url, json=result, headers=token)
    assert first.status_code == 200, first.text
    assert approval_status(body["approval"]["approval_id"]) == "consumed"
    assert_problem(setup.client.post(url, json=result, headers=token), 409, "ACTION_NOT_EXECUTABLE")


# ------------------------------------------------------------------ webhook (9.13)


def test_webhook_is_signed_sent_once_and_has_no_parameters(setup: Setup) -> None:
    _, _, body = pending(setup)
    received: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(204)

    secret = "test-only-webhook-signing-key"  # noqa: S105 - fake value for the test
    settings = settings_for_test().model_copy(
        update={
            "approval_webhook_url": "https://hooks.example.test/reinly",
            "approval_webhook_secret": SecretStr(secret),
            "dashboard_url": "https://reinly.example.test",
        }
    )

    async def run() -> int:
        engine = create_engine(settings)
        redis = create_redis(settings)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            factory = create_session_factory(engine)
            sent = await notify_pending(factory, redis, settings, client)
            sent += await notify_pending(factory, redis, settings, client)  # already notified
            return sent
        finally:
            await client.aclose()
            await redis.aclose()
            await engine.dispose()

    asyncio.run(run())
    mine = [r for r in received if body["approval"]["approval_id"] in r.content.decode()]
    assert len(mine) == 1
    request = mine[0]
    expected = hmac.new(
        secret.encode(), request.headers["X-Reinly-Timestamp"].encode() + b"." + request.content,
        hashlib.sha256,
    ).hexdigest()  # fmt: skip
    assert request.headers["X-Reinly-Signature"] == f"sha256={expected}"
    sent = json.loads(request.content)
    assert sent["url"] == f"https://reinly.example.test/approvals/{body['approval']['approval_id']}"
    assert "parameters" not in sent
    assert "canonical_action" not in sent
