"""MVP end-to-end scenarios (14.1, 14.2).

Every risk category from proposal to outcome, through the real API, decision engine, approval
service and execution gateway (in-process, over ASGI), plus a two-agent scenario on a shared
resource. The fixture is the gateway suite's: a real workspace directory, real PostgreSQL and
Redis, and an approver who does not own the agents.
"""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Execution
from reinly_server.risk.config import default_content
from reinly_server.tokens.models import ExecutionToken

from .auth_helpers import assert_problem, bearer, run_db
from .test_gateway import Setup, agent, audit_events, propose, read, setup  # noqa: F401

# ------------------------------------------------------------------ helpers


def set_file_base(s: Setup, **points: int) -> None:
    """Pin the base points for action types so a scenario lands in the category it tests."""
    current = s.client.get("/v1/risk/config", headers=s.admin).json()["version"]
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"].update(points)
    response = s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "scenario"},
        headers={**s.admin, "If-Match": f'"{current}"'},
    )
    assert response.status_code == 200, response.text


def write(path: str, content: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_write",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {"content": content, "overwrite": True, "create_dirs": True},
    }


def executions(action_id: str) -> int:
    async def work(session: AsyncSession) -> int:
        count = await session.scalar(
            select(func.count()).select_from(Execution).where(Execution.action_id == action_id)
        )
        return int(count or 0)

    return run_db(work)


def tokens(action_id: str) -> int:
    async def work(session: AsyncSession) -> int:
        count = await session.scalar(
            select(func.count())
            .select_from(ExecutionToken)
            .where(ExecutionToken.action_id == action_id)
        )
        return int(count or 0)

    return run_db(work)


def status(s: Setup, token: dict[str, str], action_id: str) -> dict[str, Any]:
    body: dict[str, Any] = s.client.get(f"/v1/actions/{action_id}", headers=token).json()
    return body


def approve(s: Setup, approval_id: str, **extra: Any) -> Any:
    return s.client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "scenario approval", **extra},
        headers=s.approver,
    )


# ------------------------------------------------------------------ 14.1: each category


def test_low_runs_automatically_through_the_gateway(setup: Setup) -> None:  # noqa: F811
    _, token = agent(setup)
    body = propose(setup, token)
    assert body["decision"]["category"] == "LOW"
    assert body["status"] == "succeeded"
    assert body["result"]["source"] == "gateway"
    assert executions(body["action_id"]) == 1
    events = audit_events(body["action_id"])
    for expected in (
        "action.proposed",
        "action.decided",
        "execution.token_issued",
        "action.executed",
    ):
        assert expected in events, (expected, events)
    assert events.index("action.proposed") < events.index("action.decided")
    assert events.index("action.decided") < events.index("execution.token_issued")


def test_medium_waits_for_a_human_then_runs_once(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=40)
    _, token = agent(setup)
    body = propose(setup, token, write("out/report.txt", "medium\n"))
    assert body["decision"]["category"] == "MEDIUM"
    assert body["status"] == "pending_approval"
    assert executions(body["action_id"]) == 0  # nothing runs before the decision
    refused = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert_problem(refused, 409, "ACTION_NOT_EXECUTABLE")

    assert approve(setup, body["approval"]["approval_id"]).status_code == 200
    ran = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert ran.json()["status"] == "succeeded", ran.text
    assert (setup.root / "out" / "report.txt").read_text() == "medium\n"
    setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert executions(body["action_id"]) == 1  # a second call reports, it does not re-run


def test_medium_rejected_never_runs(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=40)
    _, token = agent(setup)
    body = propose(setup, token, write("out/rejected.txt", "no\n"))
    rejected = setup.client.post(
        f"/v1/approvals/{body['approval']['approval_id']}/reject",
        json={"reason": "not needed"},
        headers=setup.approver,
    )
    assert rejected.status_code == 200, rejected.text
    assert status(setup, token, body["action_id"])["status"] == "rejected"
    refused = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert_problem(refused, 409, "ACTION_NOT_EXECUTABLE")
    assert not (setup.root / "out" / "rejected.txt").exists()
    assert tokens(body["action_id"]) == 0


def test_high_needs_a_flagged_approval_with_the_typed_hash(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=75)
    _, token = agent(setup)
    body = propose(setup, token, write("out/high.txt", "high\n"))
    assert body["decision"]["category"] == "HIGH"
    assert body["approval"]["flagged"] is True
    approval_id = body["approval"]["approval_id"]
    assert_problem(approve(setup, approval_id), 422, "APPROVAL_CONFIRMATION_MISMATCH")
    assert_problem(
        approve(setup, approval_id, confirmation="00000000"), 422, "APPROVAL_CONFIRMATION_MISMATCH"
    )
    prefix = body["action_hash"].removeprefix("sha256:")[:8]
    assert approve(setup, approval_id, confirmation=prefix).status_code == 200
    ran = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert ran.json()["status"] == "succeeded", ran.text
    assert (setup.root / "out" / "high.txt").read_text() == "high\n"


def test_prohibited_is_blocked_whatever_the_score(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=0)  # the lowest possible score
    _, token = agent(setup)
    body = propose(setup, token, write(".env", "SECRET=1\n"))
    assert body["status"] == "blocked"
    assert body["decision"]["category"] == "PROHIBITED"
    assert body["reason_code"] == "POLICY_DENIED"
    assert tokens(body["action_id"]) == 0
    assert executions(body["action_id"]) == 0
    assert not (setup.root / ".env").exists()
    refused = setup.client.post(f"/v1/actions/{body['action_id']}/execute", headers=token)
    assert_problem(refused, 409, "ACTION_NOT_EXECUTABLE")


def test_an_approval_covers_only_the_exact_payload(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=40)
    _, token = agent(setup)
    first = propose(setup, token, write("out/a.txt", "approved content\n"))
    assert approve(setup, first["approval"]["approval_id"]).status_code == 200
    # Same target, different content: a new action with its own approval, not covered.
    second = propose(setup, token, write("out/a.txt", "something else\n"))
    assert second["status"] == "pending_approval"
    assert second["action_hash"] != first["action_hash"]
    refused = setup.client.post(f"/v1/actions/{second['action_id']}/execute", headers=token)
    assert_problem(refused, 409, "ACTION_NOT_EXECUTABLE")


# ------------------------------------------------------------------ 14.2: two agents


def test_two_agents_on_a_shared_resource(setup: Setup) -> None:  # noqa: F811
    set_file_base(setup, file_write=40)
    alpha_id, alpha = agent(setup)
    _, beta = agent(setup)

    # Both read the same file at the same time: separate actions, tokens and executions.
    with ThreadPoolExecutor(max_workers=2) as pool:
        reads = list(pool.map(lambda t: propose(setup, t), [alpha, beta]))
    assert [r["status"] for r in reads] == ["succeeded", "succeeded"]
    assert reads[0]["action_id"] != reads[1]["action_id"]
    assert all(executions(r["action_id"]) == 1 for r in reads)

    # Each agent's identical write is its own action: the hash includes the agent.
    a_write = propose(setup, alpha, write("shared/config.txt", "v1\n"))
    b_write = propose(setup, beta, write("shared/config.txt", "v1\n"))
    assert a_write["action_hash"] != b_write["action_hash"]
    assert approve(setup, a_write["approval"]["approval_id"]).status_code == 200

    # Beta can neither see nor run Alpha's approved action.
    assert setup.client.get(f"/v1/actions/{a_write['action_id']}", headers=beta).status_code == 404
    stolen = setup.client.post(f"/v1/actions/{a_write['action_id']}/execute", headers=beta)
    assert stolen.status_code == 404
    # Beta's own action is still waiting for its own approval.
    assert status(setup, beta, b_write["action_id"])["status"] == "pending_approval"

    # Suspending Alpha stops Alpha only, and cancels Alpha's approved-but-unrun action.
    suspended = setup.client.post(
        f"/v1/agents/{alpha_id}/suspend", json={"reason": "scenario"}, headers=setup.admin
    )
    assert suspended.status_code == 200, suspended.text
    assert (
        setup.client.post("/v1/actions", json={"action": read()}, headers=alpha).status_code == 403
    )
    blocked = setup.client.post(f"/v1/actions/{a_write['action_id']}/execute", headers=alpha)
    assert blocked.status_code == 403
    assert not (setup.root / "shared" / "config.txt").exists()
    assert propose(setup, beta)["status"] == "succeeded"
    assert status(setup, beta, b_write["action_id"])["status"] == "pending_approval"


def test_a_child_agent_is_stopped_with_its_parent(setup: Setup) -> None:  # noqa: F811
    parent_id, parent = agent(setup)
    child = setup.client.post(
        "/v1/agents",
        json={"name": setup.world.name(), "parent_id": parent_id, "roles": ["developer"]},
        headers=setup.admin,
    )
    assert child.status_code == 201, child.text
    key = child.json()["api_key"]["api_key"]
    child_token = bearer(
        setup.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    )
    assert propose(setup, child_token)["status"] == "succeeded"
    setup.client.post(
        f"/v1/agents/{parent_id}/suspend", json={"reason": "team stop"}, headers=setup.admin
    )
    assert (
        setup.client.post("/v1/actions", json={"action": read()}, headers=child_token).status_code
        == 403
    )
    assert (
        setup.client.post("/v1/actions", json={"action": read()}, headers=parent).status_code == 403
    )


def test_agents_show_when_they_last_acted(setup: Setup) -> None:  # noqa: F811
    """Defect found in the MVP walkthrough (14.6): last_action_at was never filled in."""
    agent_id, token = agent(setup)
    assert (
        setup.client.get(f"/v1/agents/{agent_id}", headers=setup.admin).json()["last_action_at"]
        is None
    )
    body = propose(setup, token)
    one = setup.client.get(f"/v1/agents/{agent_id}", headers=setup.admin).json()
    assert one["last_action_at"] is not None
    assert one["last_action_at"][:19] == body["received_at"][:19]
    listed = setup.client.get("/v1/agents", headers=setup.admin).json()["items"]
    assert (
        next(a for a in listed if a["agent_id"] == agent_id)["last_action_at"]
        == one["last_action_at"]
    )
