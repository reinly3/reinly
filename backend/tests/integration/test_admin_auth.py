"""Dashboard login, sessions, lockout and the audit log against PostgreSQL and Redis (Phase 4)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.models import AuditLog
from reinly_server.auth.models import User
from reinly_server.seed import seed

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


def user_events(user_id: str) -> list[str]:
    async def work(session: AsyncSession) -> list[str]:
        rows = await session.scalars(
            select(AuditLog.event_type).where(AuditLog.subject_id == user_id).order_by(AuditLog.id)
        )
        return list(rows.all())

    return run_db(work)


def set_status(user_id: str, status: str) -> None:
    async def work(session: AsyncSession) -> None:
        user = await session.get(User, user_id)
        assert user is not None
        user.status = status

    run_db(work)


def test_login_refresh_logout(world: World) -> None:
    person = world.users["approver"]
    with api_client() as client:
        response = client.post(
            "/v1/admin/auth/login",
            json={"email": person.email.upper(), "password": person.password},
        )
        assert response.status_code == 200, response.text
        assert_matches("AdminTokens", response)
        tokens: dict[str, Any] = response.json()
        assert tokens["user"]["role"] == "approver"
        assert tokens["expires_in"] == 900
        assert client.get("/v1/agents", headers=bearer(tokens["access_token"])).status_code == 200

        refreshed = client.post(
            "/v1/admin/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert refreshed.status_code == 200, refreshed.text
        assert_matches("AdminTokens", refreshed)
        new = refreshed.json()
        assert new["refresh_token"] != tokens["refresh_token"]
        # The old session ended with the rotation.
        assert_problem(
            client.get("/v1/agents", headers=bearer(tokens["access_token"])),
            401,
            "AUTH_INVALID_CREDENTIALS",
        )
        assert client.get("/v1/agents", headers=bearer(new["access_token"])).status_code == 200

        logout = client.post("/v1/admin/auth/logout", headers=bearer(new["access_token"]))
        assert logout.status_code == 204
        assert_problem(
            client.get("/v1/agents", headers=bearer(new["access_token"])),
            401,
            "AUTH_INVALID_CREDENTIALS",
        )
    events = user_events(person.user_id)
    for event in ("auth.login_succeeded", "auth.session_refreshed", "auth.logout"):
        assert event in events


def test_reused_refresh_token_ends_every_session(world: World) -> None:
    person = world.users["auditor"]
    with api_client() as client:
        first = login(client, person)
        rotated = client.post(
            "/v1/admin/auth/refresh", json={"refresh_token": first["refresh_token"]}
        ).json()
        other = login(client, person)  # a second, independent session
        reuse = client.post(
            "/v1/admin/auth/refresh", json={"refresh_token": first["refresh_token"]}
        )
        assert_problem(reuse, 401, "AUTH_INVALID_CREDENTIALS")
        for tokens in (rotated, other):
            assert_problem(
                client.get("/v1/agents", headers=bearer(tokens["access_token"])),
                401,
                "AUTH_INVALID_CREDENTIALS",
            )
        assert_problem(
            client.post("/v1/admin/auth/refresh", json={"refresh_token": "made-up"}),
            401,
            "AUTH_INVALID_CREDENTIALS",
        )
    assert "auth.refresh_reuse_detected" in user_events(person.user_id)


def test_wrong_password_locks_the_account(world: World) -> None:
    person = world.users["superadmin"]
    settings = settings_for_test(login_max_failures=3, login_lockout_s=600)
    with api_client(settings) as client:
        for _ in range(3):
            response = client.post(
                "/v1/admin/auth/login", json={"email": person.email, "password": "wrong-password"}
            )
            assert_problem(response, 401, "AUTH_INVALID_CREDENTIALS")
        # Locked: even the right password is refused, with the same answer as a wrong one.
        locked = client.post(
            "/v1/admin/auth/login", json={"email": person.email, "password": person.password}
        )
        assert_problem(locked, 401, "AUTH_INVALID_CREDENTIALS")
        assert locked.json()["detail"] == response.json()["detail"]
    events = user_events(person.user_id)
    assert events.count("auth.login_failed") == 3
    assert "auth.login_refused" in events


def test_unknown_and_disabled_users_get_the_same_answer(world: World) -> None:
    person = world.users["approver"]
    with api_client() as client:
        unknown = client.post(
            "/v1/admin/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"}
        )
        assert_problem(unknown, 401, "AUTH_INVALID_CREDENTIALS")
        tokens = login(client, person)
        set_status(person.user_id, "disabled")
        disabled = client.post(
            "/v1/admin/auth/login", json={"email": person.email, "password": person.password}
        )
        assert_problem(disabled, 401, "AUTH_INVALID_CREDENTIALS")
        assert disabled.json()["detail"] == unknown.json()["detail"]
        # Disabling also ends existing sessions on their next request.
        assert_problem(
            client.get("/v1/agents", headers=bearer(tokens["access_token"])),
            401,
            "AUTH_INVALID_CREDENTIALS",
        )
        assert_problem(
            client.post("/v1/admin/auth/login", json={"email": person.email}),
            422,
            "VALIDATION_ERROR",
        )


def test_login_attempts_are_rate_limited_per_ip(world: World) -> None:
    settings = settings_for_test(login_attempts_per_minute=2)
    person = world.users["auditor"]
    with api_client(settings) as client:
        statuses = []
        for _ in range(4):
            response = client.post(
                "/v1/admin/auth/login", json={"email": person.email, "password": "wrong-password"}
            )
            statuses.append(response.status_code)
            if response.status_code == 429:
                assert_problem(response, 429, "RATE_LIMITED")
                assert int(response.headers["retry-after"]) >= 1
                break
    # Other tests share the per-IP counter for this minute, so the limit may hit earlier.
    assert statuses[-1] == 429
    assert len(statuses) <= 3


def test_logout_needs_a_token() -> None:
    with api_client() as client:
        assert_problem(client.post("/v1/admin/auth/logout"), 401, "AUTH_INVALID_CREDENTIALS")


async def test_audit_log_is_append_only(session: AsyncSession) -> None:
    await session.execute(
        text(
            "INSERT INTO reinly.audit_log (tenant_id, event_type, actor_type, actor_id, "
            "subject_type, subject_id) VALUES ('ten_x', 'test.event', 'system', 's', 't', 'x')"
        )
    )
    for statement in (
        "UPDATE reinly.audit_log SET event_type = 'changed' WHERE subject_id = 'x'",
        "DELETE FROM reinly.audit_log WHERE subject_id = 'x'",
        "TRUNCATE reinly.audit_log",
    ):
        with pytest.raises(DBAPIError, match=r"append-only|sealed|modified"):
            async with session.begin_nested():  # the savepoint is rolled back on the error
                await session.execute(text(statement))


def test_seed_creates_the_bootstrap_admin_once() -> None:
    email = "seed-admin@example.com"
    passwords: list[str] = []
    settings = settings_for_test(bootstrap_admin_email=email)
    first = asyncio.run(seed(settings, on_generated_password=lambda _e, p: passwords.append(p)))
    second = asyncio.run(seed(settings, on_generated_password=lambda _e, p: passwords.append(p)))
    assert first == second
    assert first["admin_email"] == email
    assert len(passwords) <= 1  # generated once at most (zero if an earlier run created it)
    if passwords:
        with api_client() as client:
            response = client.post(
                "/v1/admin/auth/login", json={"email": email, "password": passwords[0]}
            )
            assert response.status_code == 200, response.text
            assert response.json()["user"]["role"] == "superadmin"
