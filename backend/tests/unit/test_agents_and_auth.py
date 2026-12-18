"""Phase 4 rules that need no database: request validation, cursors, config, fail-closed wiring.

Database behaviour (registration, keys, sessions, lockout) is covered by the integration
tests in tests/integration/test_agent_registry.py and test_admin_auth.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from reinly_server.agents.schemas import AgentCreate, AgentUpdate, KeyCreateRequest
from reinly_server.agents.service import decode_cursor, encode_cursor
from reinly_server.auth.service import AgentStoppedError, key_is_usable
from reinly_server.core.config import load_settings
from reinly_server.core.errors import ErrorCode, ValidationFailedError
from reinly_server.core.ids import new_id

# ------------------------------------------------------------------ request bodies


@pytest.mark.parametrize("name", ["coder", "a", "my-agent_2", "x" * 63])
def test_valid_agent_names(name: str) -> None:
    assert AgentCreate(name=name).name == name


@pytest.mark.parametrize("name", ["", "Coder", "-x", "_x", "x" * 64, "has space", "ä"])
def test_invalid_agent_names(name: str) -> None:
    with pytest.raises(ValidationError):
        AgentCreate(name=name)


def test_agent_create_defaults_and_dedup() -> None:
    agent = AgentCreate(name="coder", tags=["a", "b", "a"])
    assert agent.enforcement_mode == "gateway"
    assert agent.max_advisory_category == "MEDIUM"
    assert agent.tags == ["a", "b"]


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "unknown": 1},
        {"name": "x", "roles": ["a", "a"]},
        {"name": "x", "max_advisory_category": "PROHIBITED"},
        {"name": "x", "enforcement_mode": "none"},
        {"name": "x", "tags": ["t"] * 21},
        {"name": "x", "tags": [""]},
        {"name": "x", "parent_id": "agt_123"},
        {"name": "x", "description": "d" * 2001},
    ],
)
def test_agent_create_rejects(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AgentCreate.model_validate(body)


def test_agent_update_returns_only_sent_fields() -> None:
    update = AgentUpdate.model_validate({"tags": ["b", "b"], "framework_version": "2"})
    assert update.changes() == {"tags": ["b"], "framework_version": "2"}


@pytest.mark.parametrize(
    "body", [{}, {"tags": None}, {"description": None}, {"name": "x"}, {"status": "active"}]
)
def test_agent_update_rejects(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AgentUpdate.model_validate(body)


def test_key_request_limits() -> None:
    assert KeyCreateRequest().revoke_existing_after_seconds is None
    assert KeyCreateRequest(revoke_existing_after_seconds=0).revoke_existing_after_seconds == 0
    for value in (-1, 604_801):
        with pytest.raises(ValidationError):
            KeyCreateRequest(revoke_existing_after_seconds=value)


# ------------------------------------------------------------------ cursors and key state


def test_cursor_round_trip() -> None:
    agent_id = new_id("agt")
    assert decode_cursor(encode_cursor(agent_id)) == agent_id


@pytest.mark.parametrize("cursor", ["", "%%%", "bm90LWFuLWlk", encode_cursor("usr_" + "0" * 26)])
def test_bad_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(ValidationFailedError):
        decode_cursor(cursor)


def test_key_usability() -> None:
    now = datetime.now(UTC)
    earlier, later = now - timedelta(seconds=1), now + timedelta(hours=1)

    def key(revoked: datetime | None = None, expires: datetime | None = None) -> Any:
        return SimpleNamespace(revoked_at=revoked, expires_at=expires)

    assert key_is_usable(key(), now)
    assert key_is_usable(key(revoked=later), now)  # rotation overlap: revoked in the future
    assert key_is_usable(key(expires=later), now)
    assert not key_is_usable(key(revoked=earlier), now)
    assert not key_is_usable(key(revoked=now), now)
    assert not key_is_usable(key(expires=earlier), now)


def test_stopped_agents_get_specific_codes() -> None:
    assert AgentStoppedError("suspended").code is ErrorCode.AGENT_SUSPENDED
    assert AgentStoppedError("deactivated").code is ErrorCode.AGENT_DEACTIVATED
    assert AgentStoppedError("suspended").status == 403


# ------------------------------------------------------------------ configuration


def test_agent_token_lifetime_is_capped_at_15_minutes() -> None:
    assert load_settings(env="test").agent_token_ttl_s == 900
    with pytest.raises(ValidationError):
        load_settings(env="test", agent_token_ttl_s=901)


PLACEHOLDER = "change-me-local-only"  # the documented placeholder from .env.example


def test_placeholder_bootstrap_password_is_refused_outside_local() -> None:
    with pytest.raises(ValidationError, match="BOOTSTRAP_ADMIN_PASSWORD"):
        load_settings(
            env="staging",
            secret_key="k" * 48,
            database_url="postgresql://u:real-password@db:5432/reinly",
            bootstrap_admin_password=PLACEHOLDER,
        )
    assert load_settings(env="local", bootstrap_admin_password=PLACEHOLDER)


# ------------------------------------------------------------------ fail closed without a database


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/agents", None),
        ("POST", "/v1/agents", {"name": "coder"}),
        ("GET", "/v1/agents/me", None),
        ("POST", "/v1/auth/token", None),
        ("POST", "/v1/admin/auth/login", {"email": "a@example.com", "password": "x"}),
        ("POST", "/v1/admin/auth/logout", None),
        ("POST", "/v1/actions", {"action": {}}),
        ("GET", "/v1/actions", None),
        ("GET", "/v1/actions/act_01JF0000000000000000000000", None),
        ("POST", "/v1/actions/act_01JF0000000000000000000000/cancel", None),
        ("GET", "/v1/audit", None),
        ("POST", "/v1/audit/verify", None),
    ],
)
def test_no_database_means_no_access(
    client: TestClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    """The unit-test app has no database: every protected route refuses, none succeeds."""
    response = client.request(method, path, json=body, headers={"Authorization": "Bearer x"})
    assert response.status_code == 503
    assert response.json()["code"] == "GOVERNANCE_UNAVAILABLE"
