"""Decision engine end to end: propose -> policy + risk -> decision (Phase 8, task 8.9)."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.models import AuditLog
from reinly_server.decision.models import DecisionRecord
from reinly_server.risk.config import default_content

from .auth_helpers import World, api_client, assert_matches, bearer, login, make_world, run_db


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    with api_client() as client:
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        yield Setup(client, world, admin)


def agent(s: Setup, **body: Any) -> dict[str, str]:
    response = s.client.post("/v1/agents", json={"name": s.world.name(), **body}, headers=s.admin)
    assert response.status_code == 201, response.text
    key = response.json()["api_key"]["api_key"]
    token = s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return bearer(token)


def read(path: str = "src/app.py") -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }


def propose(s: Setup, token: dict[str, str], action: dict[str, Any], **envelope: Any) -> Any:
    response = s.client.post("/v1/actions", json={"action": action, **envelope}, headers=token)
    assert response.status_code in (200, 202), response.text
    assert_matches("ActionStatus", response)
    return response.json()


def record(action_id: str) -> DecisionRecord | None:
    async def work(session: AsyncSession) -> DecisionRecord | None:
        row = await session.scalar(
            select(DecisionRecord).where(DecisionRecord.action_id == action_id)
        )
        if row is not None:
            session.expunge(row)
        return row

    return run_db(work)


def decided_entry(action_id: str) -> dict[str, Any]:
    async def work(session: AsyncSession) -> dict[str, Any]:
        data = await session.scalar(
            select(AuditLog.data).where(
                AuditLog.subject_id == action_id, AuditLog.event_type == "action.decided"
            )
        )
        assert data is not None
        return dict(data)

    return run_db(work)


def set_base(s: Setup, points: int, version: str = "1") -> None:
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = points
    response = s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "test"},
        headers={**s.admin, "If-Match": f'"{version}"'},
    )
    assert response.status_code == 200, response.text


def test_low_risk_allowed_action_is_approved_and_recorded(setup: Setup) -> None:
    developer = agent(setup, roles=["developer"])
    body = propose(setup, developer, read())
    assert body["status"] == "approved"
    decision = body["decision"]
    assert (decision["outcome"], decision["category"]) == ("allow", "LOW")
    assert 0 <= decision["risk_score"] < 30

    row = record(body["action_id"])
    assert row is not None
    assert (row.outcome, row.category, row.risk_score) == ("allow", "LOW", decision["risk_score"])
    assert row.policy_set_version_id.startswith("psv_")
    assert row.risk_config_version_id.startswith("rcv_")
    assert row.risk_explanation["available"] is True
    assert row.evaluation_ms >= 0
    entry = decided_entry(body["action_id"])
    assert entry["decision_id"] == row.id
    assert entry["policy_set_version_id"] == row.policy_set_version_id

    again = setup.client.get(f"/v1/actions/{body['action_id']}", headers=developer).json()
    assert again["decision"] == decision


def test_policy_deny_blocks_whatever_the_score(setup: Setup) -> None:
    developer = agent(setup, roles=["developer"])
    shell = {
        "schema_version": "1.0",
        "type": "terminal_exec",
        "target": {"kind": "terminal", "sandbox": "default"},
        "parameters": {"shell": "rm -rf /"},
    }
    body = propose(setup, developer, shell)
    assert (body["status"], body["reason_code"]) == ("blocked", "POLICY_DENIED")
    decision = body["decision"]
    assert (decision["outcome"], decision["category"]) == ("deny", "PROHIBITED")
    assert decision["matched_rules"][0]["rule_id"] == "deny-destructive-root"
    row = record(body["action_id"])
    assert row is not None
    assert row.risk_explanation["features"]["cmd.recursive_delete"] is True  # risk still ran


def test_no_role_means_no_permission(setup: Setup) -> None:
    nobody = agent(setup)
    body = propose(setup, nobody, read())
    assert (body["status"], body["reason_code"]) == ("blocked", "NO_PERMISSION")
    assert body["decision"]["category"] == "PROHIBITED"


@pytest.mark.parametrize(
    ("points", "outcome", "category", "flagged"),
    [(40, "require_approval", "MEDIUM", False), (80, "require_flagged_approval", "HIGH", True)],
)
def test_risk_raises_an_allowed_action_to_approval(
    setup: Setup, points: int, outcome: str, category: str, flagged: bool
) -> None:
    developer = agent(setup, roles=["developer"])
    set_base(setup, points)
    body = propose(setup, developer, read())
    assert body["status"] == "pending_approval"
    assert (body["decision"]["outcome"], body["decision"]["category"]) == (outcome, category)
    approval = decided_entry(body["action_id"])["approval"]
    assert approval["flagged"] is flagged
    assert approval["min_approvers"] >= 1


def test_advisory_agent_above_its_limit_needs_gateway_mode(setup: Setup) -> None:
    advisor = agent(
        setup, roles=["developer"], enforcement_mode="advisory", max_advisory_category="LOW"
    )
    set_base(setup, 40)
    body = propose(setup, advisor, read(), enforcement="advisory")
    assert (body["status"], body["reason_code"]) == ("blocked", "GATEWAY_MODE_REQUIRED")
    assert (body["decision"]["outcome"], body["decision"]["category"]) == ("deny", "MEDIUM")


def test_admin_list_shows_and_filters_by_category(setup: Setup) -> None:
    developer = agent(setup, roles=["developer"])
    allowed = propose(setup, developer, read())["action_id"]
    nobody = agent(setup)
    denied = propose(setup, nobody, read())["action_id"]

    def items(**params: Any) -> dict[str, dict[str, Any]]:
        response = setup.client.get("/v1/actions", params=params, headers=setup.admin)
        assert response.status_code == 200, response.text
        return {a["action_id"]: a for a in response.json()["items"]}

    assert set(items(category="PROHIBITED")) == {denied}
    low = items(category="LOW")
    assert set(low) == {allowed}
    assert low[allowed]["risk_score"] is not None


def test_engine_error_blocks_without_a_decision(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reinly_server.risk import features

    def broken(_: Any) -> dict[str, Any]:
        raise RuntimeError("extractor bug")

    monkeypatch.setattr(features, "EXTRACTORS", [*features.EXTRACTORS, broken])
    developer = agent(setup, roles=["developer"])
    body = propose(setup, developer, read())
    assert (body["status"], body["reason_code"]) == ("blocked", "GOVERNANCE_ERROR")
    assert body["decision"] is None
    assert record(body["action_id"]) is None
