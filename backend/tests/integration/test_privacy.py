"""Data retention, erasure and export (task 18.7)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.audit.models import AuditLog
from reinly_server.auth.models import User, UserSession
from reinly_server.privacy import cli
from reinly_server.privacy.service import (
    PURGED,
    PrivacyError,
    erase_user,
    export_user,
    purge_action_data,
    purge_old_sessions,
)

from .auth_helpers import World, api_client, bearer, login, make_world, run_db
from .test_decisions import read, set_base

LATER = datetime.now(UTC) + timedelta(days=120)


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


def agent(s: Setup) -> dict[str, str]:
    body = {"name": s.world.name(), "roles": ["developer"]}
    key = s.client.post("/v1/agents", json=body, headers=s.admin).json()["api_key"]["api_key"]
    return bearer(s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"])


def shell(command: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "terminal_exec",
        "target": {"kind": "terminal", "sandbox": "default"},
        "parameters": {"shell": command},
        "context": {"agent_reasoning": "the user asked me to clean up"},
    }


def propose(s: Setup, headers: dict[str, str], action: dict[str, Any]) -> dict[str, Any]:
    reply = s.client.post(
        "/v1/actions", json={"action": action, "wait_seconds": 0}, headers=headers
    )
    assert reply.status_code in (200, 202), reply.text
    body: dict[str, Any] = reply.json()
    return body


def row(action_id: str) -> Action:
    async def work(session: AsyncSession) -> Action:
        found = await session.scalar(select(Action).where(Action.id == action_id))
        assert found is not None
        session.expunge(found)
        return found

    return run_db(work)


def purge(now: datetime = LATER, days: int = 90) -> int:
    async def work(session: AsyncSession) -> int:
        result = await purge_action_data(session, days, batch=10_000, now=now)
        await session.commit()
        return result.actions

    return run_db(work)


# ------------------------------------------------------------------ action data retention


def test_retention_purges_finished_actions_but_keeps_the_record(setup: Setup) -> None:
    developer = agent(setup)
    blocked = propose(setup, developer, shell("rm -rf / --secret-token=fake-value-123"))
    assert blocked["status"] == "blocked"
    set_base(setup, 40)
    pending = propose(setup, developer, read())
    assert pending["status"] == "pending_approval"
    before = row(blocked["action_id"])
    pending_before = row(pending["action_id"])

    assert purge(now=datetime.now(UTC)) == 0  # nothing is old enough yet
    assert purge() >= 1

    after = row(blocked["action_id"])
    assert after.canonical_action["parameters"] == PURGED
    assert after.canonical_action["type"] == before.canonical_action["type"]
    assert after.action_hash == before.action_hash
    assert after.context == {}
    assert after.parameters_purged_at is not None
    assert (after.status, after.reason_code) == ("blocked", "POLICY_DENIED")

    untouched = row(pending["action_id"])
    assert untouched.parameters_purged_at is None
    assert untouched.canonical_action == pending_before.canonical_action

    detail = setup.client.get(f"/v1/actions/{blocked['action_id']}", headers=setup.admin)
    assert detail.status_code == 200, detail.text
    assert detail.json()["canonical_action"]["parameters"] == PURGED
    assert "fake-value-123" not in detail.text

    async def entries(session: AsyncSession) -> list[dict[str, Any]]:
        rows = await session.scalars(
            select(AuditLog.data).where(
                AuditLog.tenant_id == setup.world.tenant_id,
                AuditLog.event_type == "privacy.action_data_purged",
            )
        )
        return [dict(r) for r in rows]

    logged = run_db(entries)
    assert logged
    assert logged[0]["retention_days"] == 90


def _update(action_id: str, sql: str) -> None:
    async def work(session: AsyncSession) -> None:
        await session.execute(text(sql), {"id": action_id})
        await session.commit()

    run_db(work)


@pytest.mark.parametrize(
    ("finished", "sql"),
    [
        # an unfinished action's payload can never change, even to the purged form
        (False, "UPDATE reinly.actions SET parameters_purged_at = now(), canonical_action = "
                "jsonb_set(canonical_action, '{parameters}', '{\"_purged\": true}') "
                "WHERE id = :id"),
        # a finished action may only lose its parameters, not change anything else
        (True, "UPDATE reinly.actions SET parameters_purged_at = now(), canonical_action = "
               "jsonb_set(canonical_action, '{type}', '\"file_read\"') WHERE id = :id"),
        (True, "UPDATE reinly.actions SET parameters_purged_at = now(), canonical_action = "
               "jsonb_set(canonical_action, '{parameters}', '{\"shell\": \"ls\"}') WHERE id = :id"),
        # the purge marker can't be set without the purge, or the payload changed without it
        (True, "UPDATE reinly.actions SET parameters_purged_at = now() WHERE id = :id"),
        (True, "UPDATE reinly.actions SET canonical_action = jsonb_set(canonical_action, "
               "'{parameters}', '{\"_purged\": true}') WHERE id = :id"),
    ],
)  # fmt: skip
def test_the_database_allows_only_the_purge(setup: Setup, finished: bool, sql: str) -> None:
    developer = agent(setup)
    if finished:
        action_id = propose(setup, developer, shell("rm -rf /"))["action_id"]
    else:
        set_base(setup, 40)
        action_id = propose(setup, developer, read())["action_id"]
    with pytest.raises(DBAPIError, match="immutable action fields"):
        _update(action_id, sql)


def test_a_purge_is_final(setup: Setup) -> None:
    developer = agent(setup)
    action_id = propose(setup, developer, shell("rm -rf /"))["action_id"]
    purge()
    with pytest.raises(DBAPIError, match="immutable action fields"):
        _update(action_id, "UPDATE reinly.actions SET parameters_purged_at = NULL WHERE id = :id")
    with pytest.raises(DBAPIError, match="immutable action fields"):
        _update(
            action_id,
            "UPDATE reinly.actions SET canonical_action = jsonb_set(canonical_action, "
            "'{parameters}', '{\"shell\": \"rm -rf /\"}') WHERE id = :id",
        )


def test_the_command_counts_then_applies(
    setup: Setup, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    developer = agent(setup)
    propose(setup, developer, shell("rm -rf /"))
    monkeypatch.setenv("REINLY_ACTION_DATA_RETENTION_DAYS", "1")
    monkeypatch.setattr(cli, "datetime", _Later)
    import reinly_server.privacy.service as service

    monkeypatch.setattr(service, "_now", lambda: LATER)
    assert cli.main(["purge"]) == 0
    counted = json.loads(capsys.readouterr().out)
    assert counted["applied"] is False
    assert counted["actions_to_purge"] >= 1
    assert cli.main(["purge", "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["applied"] is True
    assert applied["actions_purged"] >= 1


class _Later(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
        return LATER


def test_old_sessions_are_deleted(setup: Setup) -> None:
    user = setup.world.users["approver"]
    login(setup.client, user)

    async def age_and_purge(session: AsyncSession) -> tuple[int, int]:
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user.user_id)
            .values(expires_at=datetime.now(UTC) - timedelta(days=60))
        )
        deleted = await purge_old_sessions(session, 30)
        left = len(
            (
                await session.scalars(
                    select(UserSession.id).where(UserSession.user_id == user.user_id)
                )
            ).all()
        )
        await session.commit()
        return deleted, left

    deleted, left = run_db(age_and_purge)
    assert deleted >= 1
    assert left == 0


# ------------------------------------------------------------------ erasure and export


def test_erasing_a_user_removes_their_data_and_their_access(setup: Setup) -> None:
    person = setup.world.users["approver"]
    tokens = login(setup.client, person)

    async def erase(session: AsyncSession) -> None:
        await erase_user(
            session, setup.world.tenant_id, person.user_id, actor="test", reason="left the company"
        )
        await session.commit()

    run_db(erase)

    async def load(session: AsyncSession) -> tuple[User, list[UserSession]]:
        user = await session.scalar(select(User).where(User.id == person.user_id))
        sessions = (
            await session.scalars(select(UserSession).where(UserSession.user_id == person.user_id))
        ).all()
        assert user is not None
        session.expunge_all()
        return user, list(sessions)

    user, sessions = run_db(load)
    assert user.email.endswith("@erased.invalid")
    assert person.email not in user.email
    assert user.display_name == "Erased user"
    assert (user.password_hash, user.oidc_subject, user.status) == (None, None, "disabled")
    assert all(s.revoked_at is not None and s.ip is None and s.user_agent is None for s in sessions)

    again = setup.client.post(
        "/v1/admin/auth/login", json={"email": person.email, "password": person.password}
    )
    assert again.status_code == 401
    refresh = setup.client.post(
        "/v1/admin/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code == 401
    assert setup.client.get("/v1/agents", headers=bearer(tokens["access_token"])).status_code == 401

    async def export(session: AsyncSession) -> dict[str, Any]:
        return await export_user(session, setup.world.tenant_id, person.user_id)

    data = run_db(export)
    assert data["user"]["erased_at"] is not None
    assert person.email not in json.dumps(data["user"])
    assert any(e["event_type"] == "user.erased" for e in data["audit_entries"])


def test_erasure_refuses_the_last_superadmin_and_twice(setup: Setup) -> None:
    admin = setup.world.users["superadmin"]
    approver = setup.world.users["approver"]

    async def attempt(session: AsyncSession, user_id: str) -> None:
        await erase_user(session, setup.world.tenant_id, user_id, actor="test", reason="x")
        await session.commit()

    with pytest.raises(PrivacyError, match="last active SuperAdmin"):
        run_db(lambda s: attempt(s, admin.user_id))
    run_db(lambda s: attempt(s, approver.user_id))
    with pytest.raises(PrivacyError, match="already been erased"):
        run_db(lambda s: attempt(s, approver.user_id))
    with pytest.raises(PrivacyError, match="no such user"):
        run_db(lambda s: attempt(s, "usr_01JF0000000000000000000000"))


def test_export_lists_sessions_and_votes(setup: Setup) -> None:
    approver = setup.world.users["approver"]
    headers = bearer(login(setup.client, approver)["access_token"])
    developer = agent(setup)
    set_base(setup, 40)
    pending = propose(setup, developer, read())
    approval_id = pending["approval"]["approval_id"]
    vote = setup.client.post(
        f"/v1/approvals/{approval_id}/approve", json={"reason": "fine"}, headers=headers
    )
    assert vote.status_code == 200, vote.text

    async def export(session: AsyncSession) -> dict[str, Any]:
        return await export_user(session, setup.world.tenant_id, approver.user_id)

    data = run_db(export)
    assert data["user"]["email"] == approver.email
    assert data["sessions"]
    assert [v["vote"] for v in data["approval_votes"]] == ["approve"]
