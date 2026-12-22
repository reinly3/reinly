"""Secrets handling audit, end to end (task 18.5).

Drives a realistic session (admin login, a failed login, agent creation, token exchange,
actions carrying secrets in their parameters, a rejected request carrying a key), then
looks everywhere a secret could leak:

* every text and JSON column of every table in the ``reinly`` and ``gateway`` schemas
  must hold no credential in plain text (API keys, tokens, passwords);
* the audit log must hold none of the secrets an agent put in its parameters;
* the application log must hold none of them either;
* error responses must not echo a credential back.

The findings and the inventory of every secret the platform handles are in
docs/security/secrets-audit.md.
"""

from __future__ import annotations

import io
import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.core.log_config import JsonFormatter

from .auth_helpers import api_client, bearer, login, make_world, run_db


@pytest.fixture
def captured_log() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(service="test", env="test"))
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)


def fake(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}{uuid.uuid4().hex}"


def columns_holding(needles: list[str]) -> list[tuple[str, str, str]]:
    """(table, column, needle) for every text/JSON column that contains a needle."""

    async def work(session: AsyncSession) -> list[tuple[str, str, str]]:
        rows = await session.execute(
            text(
                "SELECT table_schema, table_name, column_name FROM information_schema.columns "
                "WHERE table_schema IN ('reinly', 'gateway') "
                "AND data_type IN ('text', 'character varying', 'jsonb', 'json')"
            )
        )
        found = []
        for schema, table, column in rows.all():
            for needle in needles:
                hit = await session.scalar(
                    text(
                        f'SELECT 1 FROM "{schema}"."{table}" '  # noqa: S608 (catalogue names)
                        f'WHERE "{column}"::text LIKE :needle LIMIT 1'
                    ),
                    {"needle": f"%{needle}%"},
                )
                if hit:
                    found.append((f"{schema}.{table}", column, needle[:12] + "…"))
        return found

    return run_db(work)


def test_secrets_do_not_leak_into_storage_logs_or_errors(captured_log: io.StringIO) -> None:
    world = make_world()
    admin_user = world.users["superadmin"]
    wrong_password = fake("wrong-pw-")
    header_token = fake("hdr")
    db_password = fake("dbpw")
    aws_secret = "wJalr" + fake("")[:35]

    with api_client() as client:
        session = login(client, admin_user)
        admin = bearer(session["access_token"])
        refused = client.post(
            "/v1/admin/auth/login", json={"email": admin_user.email, "password": wrong_password}
        )
        assert refused.status_code == 401

        created = client.post(
            "/v1/agents", json={"name": world.name(), "roles": ["developer"]}, headers=admin
        )
        assert created.status_code == 201, created.text
        api_key = created.json()["api_key"]["api_key"]
        exchanged = client.post("/v1/auth/token", headers=bearer(api_key)).json()
        agent_token = exchanged["access_token"]
        agent = bearer(agent_token)

        actions: list[dict[str, Any]] = [
            {
                "schema_version": "1.0",
                "type": "api_call",
                "target": {"kind": "http", "host": "api.example.com", "path": "/v1/things"},
                "parameters": {
                    "method": "GET",
                    "headers": {"Authorization": "Bearer " + header_token},
                },
            },
            {
                "schema_version": "1.0",
                "type": "terminal_exec",
                "target": {"kind": "terminal", "sandbox": "default"},
                "parameters": {
                    "shell": f"psql postgresql://app:{db_password}@db.internal/app -c 'select 1'"
                },
            },
            {
                "schema_version": "1.0",
                "type": "terminal_exec",
                "target": {"kind": "terminal", "sandbox": "default"},
                "parameters": {"shell": "aws s3 ls", "env": {"AWS_SECRET_ACCESS_KEY": aws_secret}},
            },
        ]
        for action in actions:
            reply = client.post(
                "/v1/actions", json={"action": action, "wait_seconds": 0}, headers=agent
            )
            assert reply.status_code in (200, 202, 422), reply.text

        # A rejected request that carries a credential must not echo it back.
        echoed = client.post(
            "/v1/actions",
            json={"action": actions[0], "api_key": api_key, "token": agent_token},
            headers=agent,
        )
        assert echoed.status_code == 422
        assert api_key not in echoed.text
        assert agent_token not in echoed.text

        logout = client.post("/v1/admin/auth/logout", headers=admin)
        assert logout.status_code in (200, 204)

    credentials = [api_key, agent_token, session["access_token"], admin_user.password,
                   wrong_password]  # fmt: skip
    if session.get("refresh_token"):
        credentials.append(session["refresh_token"])
    assert columns_holding([admin_user.email]), "positive control: the scan finds stored text"
    assert columns_holding(credentials) == []

    parameter_secrets = [header_token, db_password, aws_secret]

    async def audit_text(session: AsyncSession) -> str:
        rows = await session.execute(
            text("SELECT data::text FROM reinly.audit_log WHERE tenant_id = :t"),
            {"t": world.tenant_id},
        )
        return "\n".join(r[0] for r in rows.all())

    audit = run_db(audit_text)
    assert audit, "the session should have written audit entries"
    assert [s[:8] for s in parameter_secrets if s in audit] == []

    log = captured_log.getvalue()
    assert "/v1/actions" in log, "positive control: the access log was captured"
    leaked = [s[:8] for s in credentials + parameter_secrets if s in log]
    assert leaked == []
