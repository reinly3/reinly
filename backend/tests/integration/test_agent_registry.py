"""Agent registry, API keys and agent authentication against PostgreSQL and Redis (Phase 4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.agents.models import AgentCredential
from reinly_server.agents.schemas import AgentCreate
from reinly_server.agents.service import AgentService
from reinly_server.audit.models import AuditLog
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.ids import new_id
from reinly_server.core.security import ADMIN_AUDIENCE, ApiKeyHasher, Security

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


@pytest.fixture
def world() -> World:
    return make_world()


@pytest.fixture
def client() -> Any:
    with api_client() as c:
        yield c


def admin_headers(client: TestClient, world: World, role: str = "superadmin") -> dict[str, str]:
    return bearer(login(client, world.users[role])["access_token"])


def register(
    client: TestClient, headers: dict[str, str], name: str, **fields: Any
) -> dict[str, Any]:
    response = client.post("/v1/agents", json={"name": name, **fields}, headers=headers)
    assert response.status_code == 201, response.text
    assert_matches("AgentCreated", response)
    body: dict[str, Any] = response.json()
    return body


def agent_token(client: TestClient, api_key: str) -> str:
    response = client.post("/v1/auth/token", headers=bearer(api_key))
    assert response.status_code == 200, response.text
    assert_matches("AgentTokenResponse", response)
    token: str = response.json()["access_token"]
    return token


def audit_events(subject_id: str) -> list[str]:
    async def work(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type)
            .where(AuditLog.subject_id == subject_id)
            .order_by(AuditLog.id)
        )
        return list(rows.all())

    return run_db(work)


def superadmin(world: World) -> AdminPrincipal:
    user = world.users["superadmin"]
    return AdminPrincipal(
        user_id=user.user_id, tenant_id=world.tenant_id, role="superadmin", session_id="n/a"
    )


def suspend(world: World, agent_id: str) -> None:
    settings = settings_for_test()

    async def work(session: AsyncSession) -> None:
        service = AgentService(session, ApiKeyHasher(settings.secret_key.get_secret_value()))
        await service.suspend(superadmin(world), agent_id, "integration test")

    run_db(work, settings)


# ------------------------------------------------------------------ registration


def test_register_returns_key_once_and_stores_only_a_hash(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    created = register(
        client, headers, world.name(), description="coder", framework="langchain", tags=["a", "a"]
    )
    agent, key = created["agent"], created["api_key"]
    assert agent["status"] == "active"
    assert agent["depth"] == 0
    assert agent["root_id"] == agent["agent_id"]
    assert agent["parent_id"] is None
    assert agent["owner_user_id"] == world.users["superadmin"].user_id
    assert agent["tags"] == ["a"]
    assert key["api_key"].startswith("rk_live_")
    assert len(key["api_key"]) == 51
    assert key["key_prefix"] == key["api_key"][:12]

    keys = client.get(f"/v1/agents/{agent['agent_id']}/keys", headers=headers)
    assert keys.status_code == 200
    assert [k["key_id"] for k in keys.json()] == [key["key_id"]]
    assert "api_key" not in keys.json()[0]

    async def stored(session: AsyncSession) -> bytes:
        credential = await session.get(AgentCredential, key["key_id"])
        assert credential is not None
        return credential.key_hash

    digest = run_db(stored)
    assert key["api_key"].encode() not in digest
    assert len(digest) == 32
    assert audit_events(agent["agent_id"]) == ["agent.registered"]

    fetched = client.get(f"/v1/agents/{agent['agent_id']}", headers=headers)
    assert fetched.status_code == 200
    assert_matches("Agent", fetched)


def test_register_validation_and_conflicts(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    name = world.name()
    register(client, headers, name)
    assert_problem(client.post("/v1/agents", json={"name": name}, headers=headers), 409, "CONFLICT")
    for body in (
        {"name": "Bad Name"},
        {"name": world.name(), "unknown": 1},
        {"name": world.name(), "roles": ["no-such-role"]},  # unknown role (Phase 6)
        {"name": world.name(), "roles": ["Bad Role"]},
        {"name": world.name(), "owner_user_id": new_id("usr")},  # unknown user
        {"name": world.name(), "parent_id": new_id("agt")},  # unknown parent
    ):
        assert_problem(
            client.post("/v1/agents", json=body, headers=headers), 422, "VALIDATION_ERROR"
        )


def test_roles_are_enforced(client: TestClient, world: World) -> None:
    owner = admin_headers(client, world)
    agent_id = register(client, owner, world.name())["agent"]["agent_id"]
    auditor = admin_headers(client, world, "auditor")
    approver = admin_headers(client, world, "approver")

    assert client.get("/v1/agents", headers=auditor).status_code == 200
    assert client.get(f"/v1/agents/{agent_id}/keys", headers=auditor).status_code == 200
    assert client.get(f"/v1/agents/{agent_id}", headers=approver).status_code == 200
    assert_problem(client.get(f"/v1/agents/{agent_id}/keys", headers=approver), 403, "FORBIDDEN")
    for headers in (auditor, approver):
        assert_problem(
            client.post("/v1/agents", json={"name": world.name()}, headers=headers),
            403,
            "FORBIDDEN",
        )
        assert_problem(
            client.post(f"/v1/agents/{agent_id}/keys", headers=headers), 403, "FORBIDDEN"
        )


def test_admin_endpoints_need_an_admin_token(client: TestClient, world: World) -> None:
    created = register(client, admin_headers(client, world), world.name())
    token = agent_token(client, created["api_key"]["api_key"])
    for headers in ({}, bearer("not-a-token"), bearer(token), {"Authorization": "Basic eDp5"}):
        response = client.get("/v1/agents", headers=headers)
        assert_problem(response, 401, "AUTH_INVALID_CREDENTIALS")
        assert response.headers["www-authenticate"] == "Bearer"


def test_other_tenants_agents_are_invisible(client: TestClient, world: World) -> None:
    other = make_world(("superadmin",))
    agent_id = register(client, admin_headers(client, other), world.name())["agent"]["agent_id"]
    headers = admin_headers(client, world)
    assert_problem(client.get(f"/v1/agents/{agent_id}", headers=headers), 404, "NOT_FOUND")
    assert agent_id not in [
        a["agent_id"] for a in client.get("/v1/agents", headers=headers).json()["items"]
    ]


# ------------------------------------------------------------------ list, update, deactivate


def test_list_pagination_and_filters(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    ids = sorted(
        register(client, headers, world.name("page"))["agent"]["agent_id"] for _ in range(3)
    )
    first = client.get("/v1/agents", params={"limit": 2, "q": "page-"}, headers=headers)
    assert first.status_code == 200
    assert_matches("AgentPage", first)
    assert [a["agent_id"] for a in first.json()["items"]] == ids[:2]
    cursor = first.json()["next_cursor"]
    assert cursor
    second = client.get(
        "/v1/agents", params={"limit": 2, "q": "page-", "cursor": cursor}, headers=headers
    )
    assert [a["agent_id"] for a in second.json()["items"]] == ids[2:]
    assert second.json()["next_cursor"] is None

    assert (
        client.get("/v1/agents", params={"status": "suspended"}, headers=headers).json()["items"]
        == []
    )
    team = client.get("/v1/agents", params={"root_id": ids[0]}, headers=headers).json()["items"]
    assert [a["agent_id"] for a in team] == [ids[0]]
    assert_problem(
        client.get("/v1/agents", params={"cursor": "%%%"}, headers=headers), 422, "VALIDATION_ERROR"
    )
    assert_problem(
        client.get("/v1/agents", params={"limit": 0}, headers=headers), 422, "VALIDATION_ERROR"
    )


def test_update_agent(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    agent_id = register(client, headers, world.name())["agent"]["agent_id"]
    url = f"/v1/agents/{agent_id}"
    updated = client.patch(
        url,
        json={
            "tags": ["x", "y"],
            "framework_version": "1.2",
            "owner_user_id": world.users["auditor"].user_id,
        },
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert_matches("Agent", updated)
    assert updated.json()["tags"] == ["x", "y"]
    assert updated.json()["owner_user_id"] == world.users["auditor"].user_id
    for body in ({}, {"tags": None}, {"name": "renamed"}, {"status": "active"}):
        assert_problem(client.patch(url, json=body, headers=headers), 422, "VALIDATION_ERROR")
    assert audit_events(agent_id) == ["agent.registered", "agent.updated"]


def test_deactivate_revokes_keys_and_suspends_the_team(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    root = register(client, headers, world.name("root"))
    child = register(client, headers, world.name("child"), parent_id=root["agent"]["agent_id"])
    grandchild = register(
        client, headers, world.name("grandchild"), parent_id=child["agent"]["agent_id"]
    )
    assert child["agent"]["depth"] == 1
    assert grandchild["agent"]["depth"] == 2
    assert grandchild["agent"]["root_id"] == root["agent"]["agent_id"]
    assert_problem(
        client.post(
            "/v1/agents",
            json={"name": world.name(), "parent_id": grandchild["agent"]["agent_id"]},
            headers=headers,
        ),
        422,
        "VALIDATION_ERROR",
    )

    url = f"/v1/agents/{child['agent']['agent_id']}"
    assert_problem(
        client.request("DELETE", url, json={"reason": "x"}, headers=headers),
        422,
        "VALIDATION_ERROR",
    )
    response = client.request("DELETE", url, json={"reason": "retired"}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "deactivated"
    assert response.json()["status_reason"] == "retired"

    gc = client.get(f"/v1/agents/{grandchild['agent']['agent_id']}", headers=headers).json()
    assert gc["status"] == "suspended"
    assert child["agent"]["agent_id"] in gc["status_reason"]
    assert (
        client.get(f"/v1/agents/{root['agent']['agent_id']}", headers=headers).json()["status"]
        == "active"
    )

    keys = client.get(f"{url}/keys", headers=headers).json()
    assert all(k["revoked_at"] is not None for k in keys)
    assert_problem(
        client.post("/v1/auth/token", headers=bearer(child["api_key"]["api_key"])),
        401,
        "AUTH_INVALID_CREDENTIALS",
    )
    assert_problem(client.patch(url, json={"tags": []}, headers=headers), 409, "CONFLICT")
    assert_problem(client.post(f"{url}/keys", headers=headers), 409, "CONFLICT")
    assert_problem(
        client.request("DELETE", url, json={"reason": "again"}, headers=headers), 409, "CONFLICT"
    )
    assert_problem(
        client.post(
            "/v1/agents",
            json={"name": world.name(), "parent_id": child["agent"]["agent_id"]},
            headers=headers,
        ),
        409,
        "CONFLICT",
    )
    # The deactivation, then the refused exchange of the revoked key above.
    assert audit_events(child["agent"]["agent_id"])[-2:] == [
        "agent.deactivated",
        "auth.agent_key_refused",
    ]


def test_resume_keeps_children_suspended(world: World) -> None:
    settings = settings_for_test()
    admin = superadmin(world)

    async def work(session: AsyncSession) -> tuple[str, str, str]:
        service = AgentService(session, ApiKeyHasher(settings.secret_key.get_secret_value()))
        parent, _ = await service.register(admin, AgentCreate(name=world.name("p")))
        child, _ = await service.register(
            admin, AgentCreate(name=world.name("c"), parent_id=parent.id)
        )
        await service.suspend(admin, parent.id, "pause the team")
        resumed = await service.resume(admin, parent.id, "back to work")
        return parent.id, resumed.status, (await service.get(world.tenant_id, child.id)).status

    _, parent_status, child_status = run_db(work, settings)
    assert (parent_status, child_status) == ("active", "suspended")


# ------------------------------------------------------------------ keys and agent tokens


def test_agent_token_exchange_and_me(client: TestClient, world: World) -> None:
    created = register(client, admin_headers(client, world), world.name())
    token = agent_token(client, created["api_key"]["api_key"])
    me = client.get("/v1/agents/me", headers=bearer(token))
    assert me.status_code == 200, me.text
    assert_matches("AgentSelf", me)
    assert me.json()["agent_id"] == created["agent"]["agent_id"]
    assert me.json()["global_kill_switch_engaged"] is False
    # An admin token is not an agent token.
    admin_token = login(client, world.users["superadmin"])["access_token"]
    assert_problem(
        client.get("/v1/agents/me", headers=bearer(admin_token)), 401, "AUTH_INVALID_CREDENTIALS"
    )
    events = audit_events(created["agent"]["agent_id"])
    assert "auth.agent_token_issued" in events


def test_bad_api_keys_are_refused(client: TestClient, world: World) -> None:
    created = register(client, admin_headers(client, world), world.name())
    key = created["api_key"]["api_key"]
    wrong_secret = key[:-4] + ("AAAA" if not key.endswith("AAAA") else "BBBB")
    for headers in (
        {},
        bearer("rk_live_short"),
        bearer(wrong_secret),
        bearer("rk_live_" + "Z" * 43),
        {"Authorization": key},
    ):
        assert_problem(
            client.post("/v1/auth/token", headers=headers), 401, "AUTH_INVALID_CREDENTIALS"
        )
    assert "auth.agent_key_refused" in audit_events(created["agent"]["agent_id"])


def test_revoked_key_stops_working_immediately(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    created = register(client, headers, world.name())
    agent_id, key = created["agent"]["agent_id"], created["api_key"]
    token = agent_token(client, key["api_key"])
    response = client.delete(f"/v1/agents/{agent_id}/keys/{key['key_id']}", headers=headers)
    assert response.status_code == 204
    # Both the key and tokens already issued from it are refused on the next request.
    assert_problem(
        client.post("/v1/auth/token", headers=bearer(key["api_key"])),
        401,
        "AUTH_INVALID_CREDENTIALS",
    )
    assert_problem(
        client.get("/v1/agents/me", headers=bearer(token)), 401, "AUTH_INVALID_CREDENTIALS"
    )
    assert_problem(
        client.delete(f"/v1/agents/{agent_id}/keys/{new_id('key')}", headers=headers),
        404,
        "NOT_FOUND",
    )


def test_rotation_with_and_without_overlap(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    created = register(client, headers, world.name())
    agent_id, old = created["agent"]["agent_id"], created["api_key"]["api_key"]
    url = f"/v1/agents/{agent_id}/keys"

    overlap = client.post(url, json={"revoke_existing_after_seconds": 3600}, headers=headers)
    assert overlap.status_code == 201, overlap.text
    assert_matches("ApiKeyCreated", overlap)
    agent_token(client, old)  # still valid during the overlap
    agent_token(client, overlap.json()["api_key"])

    immediate = client.post(url, json={"revoke_existing_after_seconds": 0}, headers=headers)
    assert immediate.status_code == 201
    for revoked in (old, overlap.json()["api_key"]):
        assert_problem(
            client.post("/v1/auth/token", headers=bearer(revoked)), 401, "AUTH_INVALID_CREDENTIALS"
        )
    agent_token(client, immediate.json()["api_key"])

    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    assert_problem(
        client.post(url, json={"expires_at": past}, headers=headers), 422, "VALIDATION_ERROR"
    )
    assert_problem(
        client.post(url, json={"revoke_existing_after_seconds": 604_801}, headers=headers),
        422,
        "VALIDATION_ERROR",
    )


def test_suspended_agent_is_refused_with_403(client: TestClient, world: World) -> None:
    created = register(client, admin_headers(client, world), world.name())
    token = agent_token(client, created["api_key"]["api_key"])
    suspend(world, created["agent"]["agent_id"])
    assert_problem(client.get("/v1/agents/me", headers=bearer(token)), 403, "AGENT_SUSPENDED")
    assert_problem(
        client.post("/v1/auth/token", headers=bearer(created["api_key"]["api_key"])),
        403,
        "AGENT_SUSPENDED",
    )


def test_deactivated_agent_is_refused(client: TestClient, world: World) -> None:
    headers = admin_headers(client, world)
    created = register(client, headers, world.name())
    token = agent_token(client, created["api_key"]["api_key"])
    client.request(
        "DELETE",
        f"/v1/agents/{created['agent']['agent_id']}",
        json={"reason": "done"},
        headers=headers,
    )
    response = client.get("/v1/agents/me", headers=bearer(token))
    # The key was revoked with the deactivation, so the token is refused outright.
    assert response.status_code in (401, 403)
    assert response.json()["code"] in ("AUTH_INVALID_CREDENTIALS", "AGENT_DEACTIVATED")


def test_database_down_means_refused() -> None:
    """Fail closed: with the database unreachable nothing is authenticated (503, never 2xx)."""
    settings = settings_for_test(database_url="postgresql://reinly:x@127.0.0.1:1/reinly")
    # A correctly signed admin token, so the request gets as far as the database lookup.
    token, _ = Security(settings.secret_key.get_secret_value()).tokens.sign(
        subject=new_id("usr"),
        tenant_id=new_id("ten"),
        audience=ADMIN_AUDIENCE,
        ttl_s=60,
        extra={"sid": new_id("ses")},
    )
    with api_client(settings) as client:
        for response in (
            client.get("/v1/agents", headers=bearer(token)),
            client.post("/v1/auth/token", headers=bearer("rk_live_" + "Q" * 43)),
            client.post(
                "/v1/admin/auth/login", json={"email": "a@example.com", "password": "whatever"}
            ),
        ):
            assert_problem(response, 503, "GOVERNANCE_UNAVAILABLE")
