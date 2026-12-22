"""Execution gateway end to end and the bypass suite (Phase 10: 10.1.x, 10.3.3).

The gateway app runs in process behind an ``httpx.ASGITransport``; the control plane talks
to it exactly as it would over the internal network.
"""

from __future__ import annotations

import asyncio
import base64
import copy
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from reinly_gateway.app import create_gateway_app
from reinly_gateway.config import GatewaySettings
from reinly_gateway.service import Gateway, GatewayRejected
from reinly_gateway.vault import Vault
from reinly_server.actions.models import Action, Execution
from reinly_server.agents.models import Agent
from reinly_server.approvals.models import Approval
from reinly_server.audit.models import AuditLog
from reinly_server.core.db import create_session_factory
from reinly_server.decision.models import DecisionRecord
from reinly_server.risk.config import default_content
from reinly_server.tokens.execution import (
    TTL_S,
    ExecutionTokenSigner,
    public_keys_from_jwks,
)
from reinly_server.tokens.models import ExecutionToken

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    bearer,
    login,
    make_world,
    run_db,
    settings_for_test,
)

KEK = base64.b64encode(b"t" * 32).decode()


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    approver: dict[str, str]
    root: Path
    signer: ExecutionTokenSigner
    gateway_settings: GatewaySettings


def gateway_settings(root: Path) -> GatewaySettings:
    return GatewaySettings(
        env="test",
        database_url=settings_for_test().database_url,
        file_roots={"workspace": str(root)},
        kek=KEK,
        allow_private_hosts=True,
    )


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[Setup]:
    world = make_world()
    root = tmp_path / "workspace"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hello')\n")
    settings = settings_for_test(gateway_url="http://gateway.internal")
    gw_settings = gateway_settings(root)
    with api_client(settings) as client:
        container = client.app.state.container  # type: ignore[attr-defined]
        signer: ExecutionTokenSigner = container.execution_signer
        engine = create_async_engine(gw_settings.database_url.get_secret_value())
        gw = Gateway(
            gw_settings, create_session_factory(engine), public_keys_from_jwks(signer.jwks())
        )
        app = create_gateway_app(gw_settings, gw)
        app.state.gateway = gw
        container.gateway_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway.internal"
        )

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("approver"), root, signer,
                    gw_settings)  # fmt: skip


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


def propose(
    s: Setup, token: dict[str, str], action: dict[str, Any] | None = None, **env: Any
) -> Any:
    response = s.client.post("/v1/actions", json={"action": action or read(), **env}, headers=token)
    assert response.status_code in (200, 202), response.text
    assert_matches("ActionStatus", response)
    return response.json()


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


def audit_events(action_id: str) -> list[str]:
    async def work(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == action_id)
            .order_by(AuditLog.id)
        )
        return list(rows)

    return run_db(work)


# ------------------------------------------------------------------ end to end (10.1.x)


def test_low_risk_action_executes_in_one_round_trip(setup: Setup) -> None:
    _, token = agent(setup)
    body = propose(setup, token)
    assert body["status"] == "succeeded", body
    assert body["result"]["source"] == "gateway"
    assert body["result"]["status"] == "succeeded"
    # 18.19: the agent gets what the action produced, in the response and on later reads
    assert body["result"]["content"] == "print('hello')\n"
    later = setup.client.get(f"/v1/actions/{body['action_id']}", headers=token)
    assert_matches("ActionStatus", later)
    assert later.json()["result"]["content"] == "print('hello')\n"

    async def execution(session: AsyncSession) -> tuple[Execution, ExecutionToken]:
        exe = await session.scalar(
            select(Execution).where(Execution.action_id == body["action_id"])
        )
        assert exe is not None
        issued = await session.get(ExecutionToken, exe.token_jti)
        assert issued is not None
        session.expunge_all()
        return exe, issued

    exe, issued = run_db(execution)
    assert exe.result["content"] == "print('hello')\n"
    assert issued.approval_id is None
    events = audit_events(body["action_id"])
    assert "execution.token_issued" in events
    assert "action.executed" in events


def test_approved_action_executes_once_through_the_gateway(setup: Setup) -> None:
    set_base(setup, 40)
    _, token = agent(setup)
    body = propose(setup, token)
    assert body["status"] == "pending_approval"
    approval_id = body["approval"]["approval_id"]
    vote = setup.client.post(
        f"/v1/approvals/{approval_id}/approve",
        json={"reason": "fine by me"},
        headers=setup.approver,
    )
    assert vote.status_code == 200, vote.text
    url = f"/v1/actions/{body['action_id']}/execute"
    first = setup.client.post(url, headers=token)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "succeeded"
    again = setup.client.post(url, headers=token)  # already done: reported, not re-run
    assert again.json()["status"] == "succeeded"

    async def state(session: AsyncSession) -> tuple[str, str | None]:
        approval = await session.get(Approval, approval_id)
        issued = await session.scalar(
            select(ExecutionToken.approval_id).where(ExecutionToken.action_id == body["action_id"])
        )
        assert approval is not None
        return approval.status, issued

    assert run_db(state) == ("consumed", approval_id)


def test_auto_execute_on_approval(setup: Setup) -> None:
    set_base(setup, 40)
    _, token = agent(setup)
    body = propose(setup, token, auto_execute_on_approval=True)
    approval_id = body["approval"]["approval_id"]
    setup.client.post(
        f"/v1/approvals/{approval_id}/approve", json={"reason": "go ahead"}, headers=setup.approver
    )
    status = setup.client.get(f"/v1/actions/{body['action_id']}", headers=token).json()
    assert status["status"] == "succeeded", status


def test_gateway_refusal_fails_the_action(setup: Setup) -> None:
    _, token = agent(setup)
    body = propose(setup, token, read("src/missing-root-check.py"))
    assert body["status"] == "failed"  # the file does not exist: an execution failure
    (setup.root / "src" / "link").symlink_to(setup.root.parent)
    refused = propose(setup, token, read("src/link/secret.txt"))
    assert (refused["status"], refused["reason_code"]) == ("failed", "GATEWAY_REJECTED")
    assert "gateway.rejected" in audit_events(refused["action_id"])


def test_unreachable_gateway_fails_closed(setup: Setup) -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    container = setup.client.app.state.container  # type: ignore[attr-defined]
    container.gateway_client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    _, token = agent(setup)
    body = propose(setup, token)
    assert (body["status"], body["reason_code"]) == ("failed", "EXECUTOR_UNAVAILABLE")


# ------------------------------------------------------------------ bypass suite (10.3.3)


@dataclass
class Prepared:
    action_id: str
    agent_id: str
    tenant_id: str
    decision_id: str
    action_hash: str


def prepared_action(s: Setup) -> Prepared:
    """An allowed action, moved to ``executing`` by hand (as the control plane would)."""
    container = s.client.app.state.container  # type: ignore[attr-defined]
    previous = container.settings.gateway_url
    container.settings = container.settings.model_copy(update={"gateway_url": None})
    try:
        agent_id, token = agent(s)
        body = propose(s, token)
    finally:
        container.settings = container.settings.model_copy(update={"gateway_url": previous})
    assert body["status"] == "approved"

    async def work(session: AsyncSession) -> Prepared:
        action = await session.get(Action, body["action_id"])
        decision = await session.scalar(
            select(DecisionRecord).where(DecisionRecord.action_id == body["action_id"])
        )
        assert action is not None
        assert decision is not None
        await session.execute(
            update(Action).where(Action.id == action.id).values(status="executing")
        )
        return Prepared(action.id, agent_id, action.tenant_id, decision.id, action.action_hash)

    return run_db(work)


def issue(
    s: Setup,
    p: Prepared,
    *,
    record: bool = True,
    signer: ExecutionTokenSigner | None = None,
    record_approval: bool = True,
    **claims: Any,
) -> str:
    args: dict[str, Any] = {
        "agent_id": p.agent_id, "tenant_id": p.tenant_id, "action_id": p.action_id,
        "action_hash": p.action_hash, "decision_id": p.decision_id,
    }  # fmt: skip
    args.update(claims)
    token, issued = (signer or s.signer).sign(**args)
    if record:

        async def store(session: AsyncSession) -> None:
            session.add(
                ExecutionToken(
                    jti=issued.jti, tenant_id=p.tenant_id, action_id=p.action_id,
                    decision_id=p.decision_id,
                    approval_id=claims.get("approval_id") if record_approval else None,
                    key_id=s.signer.key_id, issued_at=datetime.now(UTC),
                    expires_at=datetime.fromtimestamp(issued.issued_at + TTL_S, UTC),
                )
            )  # fmt: skip

        run_db(store)
    return token


def gateway_execute(s: Setup, action_id: str, token: str) -> Any:
    async def run() -> Any:
        engine = create_async_engine(s.gateway_settings.database_url.get_secret_value())
        try:
            gw = Gateway(
                s.gateway_settings, create_session_factory(engine),
                public_keys_from_jwks(s.signer.jwks()),
            )  # fmt: skip
            return await gw.execute(action_id, token)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_valid_token_runs_once_and_replay_is_refused(setup: Setup) -> None:
    prepared = prepared_action(setup)
    token = issue(setup, prepared)
    outcome = gateway_execute(setup, prepared.action_id, token)
    assert outcome.status == "succeeded"
    with pytest.raises(GatewayRejected, match="already used"):
        gateway_execute(setup, prepared.action_id, token)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("forged_key", "unknown signing key"),
        ("not_issued", "not issued"),
        ("expired", "expired"),
        ("other_action", "different action"),
        ("wrong_hash", "hash"),
        ("wrong_agent", "another tenant or agent"),
        ("approval_on_allow", "approval"),
    ],
)
def test_forged_or_mismatched_tokens_are_refused(setup: Setup, case: str, reason: str) -> None:
    prepared = prepared_action(setup)
    body_action = prepared.action_id
    if case == "forged_key":
        token = issue(
            setup, prepared, signer=ExecutionTokenSigner("attacker-secret-0123456789abcdef")
        )
    elif case == "not_issued":
        token = issue(setup, prepared, record=False)
    elif case == "expired":
        token = issue(setup, prepared, now=datetime.now(UTC).timestamp() - 3600)
    elif case == "other_action":
        token = issue(setup, prepared)
        body_action = "act_" + "0" * 26
    elif case == "wrong_hash":
        token = issue(setup, prepared, action_hash="sha256:" + "f" * 64)
    elif case == "wrong_agent":
        token = issue(setup, prepared, agent_id="agt_" + "0" * 26)
    else:
        token = issue(
            setup, prepared, approval_id="apr_" + "0" * 26, approval_nonce=b"n" * 16,
            record_approval=False,
        )  # fmt: skip
    with pytest.raises(GatewayRejected, match=reason):
        gateway_execute(setup, body_action, token)


def test_a_payload_tampered_in_the_database_is_refused(setup: Setup) -> None:
    prepared = prepared_action(setup)
    token = issue(setup, prepared)

    async def tamper(session: AsyncSession) -> None:
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(
            text(
                "UPDATE reinly.actions SET canonical_action = jsonb_set(canonical_action, "
                "'{target,path}', '\"etc/shadow\"') WHERE id = :id"
            ),
            {"id": prepared.action_id},
        )

    run_db(tamper)
    with pytest.raises(GatewayRejected, match="hash"):
        gateway_execute(setup, prepared.action_id, token)


def test_a_suspended_agent_cannot_execute(setup: Setup) -> None:
    prepared = prepared_action(setup)
    token = issue(setup, prepared)

    async def suspend(session: AsyncSession) -> None:
        await session.execute(
            update(Agent).where(Agent.id == prepared.agent_id).values(status="suspended")
        )

    run_db(suspend)
    with pytest.raises(GatewayRejected, match="suspended"):
        gateway_execute(setup, prepared.action_id, token)


def test_an_action_not_in_executing_state_is_refused(setup: Setup) -> None:
    prepared = prepared_action(setup)
    token = issue(setup, prepared)

    async def cancel(session: AsyncSession) -> None:
        await session.execute(
            update(Action)
            .where(Action.id == prepared.action_id)
            .values(status="cancelled", completed_at=datetime.now(UTC))
        )

    run_db(cancel)
    with pytest.raises(GatewayRejected, match="not executing"):
        gateway_execute(setup, prepared.action_id, token)


def test_gateway_http_api_refuses_without_leaking(setup: Setup) -> None:
    prepared = prepared_action(setup)

    async def call() -> httpx.Response:
        engine = create_async_engine(setup.gateway_settings.database_url.get_secret_value())
        gw = Gateway(setup.gateway_settings, create_session_factory(engine),
                     public_keys_from_jwks(setup.signer.jwks()))  # fmt: skip
        app = create_gateway_app(setup.gateway_settings, gw)
        app.state.gateway = gw
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://gw"
            ) as client:
                return await client.post(
                    "/internal/v1/execute",
                    json={"action_id": prepared.action_id, "token": "x" * 40},
                )
        finally:
            await engine.dispose()

    response = asyncio.run(call())
    assert response.status_code == 403
    assert response.json() == {"code": "GATEWAY_REJECTED", "reason": "malformed token"}


def test_vault_stores_encrypted_credentials(setup: Setup) -> None:
    async def work(session: AsyncSession) -> tuple[bytes, str]:
        vault = Vault(session, KEK, "kek-test")
        await vault.put(setup.world.tenant_id, "database", "app_db", "postgres://u:hunter22@db/x")
        row = await session.scalar(
            text("SELECT ciphertext FROM gateway.credentials WHERE tenant_id = :t"),
            {"t": setup.world.tenant_id},
        )
        return bytes(row), await vault.get(setup.world.tenant_id, "database", "app_db")

    ciphertext, plain = run_db(work)
    assert b"hunter22" not in ciphertext
    assert plain == "postgres://u:hunter22@db/x"
