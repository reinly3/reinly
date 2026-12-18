"""Audit hash chain, verification, query and export against PostgreSQL (Phase 5)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.actions.models import Action
from reinly_server.audit.chain import CheckpointSigner, force_checkpoint, seal_all
from reinly_server.audit.cli import expired_partitions
from reinly_server.audit.models import AuditCheckpoint, AuditLog
from reinly_server.audit.verify import VerifyResult, verify_tenant
from reinly_server.core.container import Container
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.ids import new_id
from reinly_server.workers import ensure_partitions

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

SETTINGS = settings_for_test()
SIGNER = CheckpointSigner(SETTINGS.secret_key.get_secret_value())


def seal_tenant_fully(tenant_id: str) -> None:
    """Seal until the tenant has no unsealed rows (the apps' own sealers may race us)."""

    async def inner() -> None:
        engine = create_engine(SETTINGS)
        factory = create_session_factory(engine)
        try:
            for _ in range(100):
                await seal_all(factory, SIGNER, checkpoint_interval_s=3600)
                async with factory() as session:
                    left = await session.scalar(
                        select(func.count())
                        .select_from(AuditLog)
                        .where(AuditLog.tenant_id == tenant_id, AuditLog.hash.is_(None))
                    )
                if not left:
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("rows stayed unsealed")
        finally:
            await engine.dispose()

    asyncio.run(inner())


def verify(tenant_id: str, from_index: int = 1) -> VerifyResult:
    async def work(session: AsyncSession) -> VerifyResult:
        return await verify_tenant(session, tenant_id, SIGNER, from_index=from_index)

    return run_db(work)


@pytest.fixture
def world() -> World:
    return make_world()


def admin_headers(client: TestClient, world: World, role: str = "superadmin") -> dict[str, str]:
    return bearer(login(client, world.users[role])["access_token"])


def make_activity(client: TestClient, world: World) -> str:
    """Some audited activity in the tenant: logins, an agent, a blocked action."""
    headers = admin_headers(client, world)
    created = client.post("/v1/agents", json={"name": world.name()}, headers=headers).json()
    token = client.post("/v1/auth/token", headers=bearer(created["api_key"]["api_key"])).json()
    action = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": "x.py"},
        "parameters": {},
    }
    response = client.post(
        "/v1/actions", json={"action": action}, headers=bearer(token["access_token"])
    )
    action_id: str = response.json()["action_id"]
    return action_id


def test_chain_seals_and_verifies(world: World) -> None:
    with api_client() as client:
        make_activity(client, world)
    seal_tenant_fully(world.tenant_id)
    result = verify(world.tenant_id)
    assert result.passed, result.first_failure
    assert result.checked_entries >= 5

    async def checkpoint(session: AsyncSession) -> int:
        await force_checkpoint(session, world.tenant_id, SIGNER)
        return int(
            await session.scalar(
                select(func.count())
                .select_from(AuditCheckpoint)
                .where(AuditCheckpoint.tenant_id == world.tenant_id)
            )
            or 0
        )

    assert run_db(checkpoint) >= 1
    assert verify(world.tenant_id).passed
    assert verify(world.tenant_id, from_index=3).passed


def test_tampering_is_detected(world: World) -> None:
    with api_client() as client:
        make_activity(client, world)
    seal_tenant_fully(world.tenant_id)
    assert verify(world.tenant_id).passed

    async def tamper(session: AsyncSession) -> None:
        # Someone with owner rights bypasses the append-only trigger and edits a sealed row.
        await session.execute(
            text("ALTER TABLE reinly.audit_log DISABLE TRIGGER audit_log_no_update")
        )
        try:
            await session.execute(
                text(
                    "UPDATE reinly.audit_log SET data = '{\"edited\": true}' "
                    "WHERE tenant_id = :t AND chain_index = 2"
                ),
                {"t": world.tenant_id},
            )
        finally:
            await session.execute(
                text("ALTER TABLE reinly.audit_log ENABLE TRIGGER audit_log_no_update")
            )

    run_db(tamper)
    result = verify(world.tenant_id)
    assert not result.passed
    assert result.checks["chain"] is False
    assert result.first_failure is not None
    assert result.first_failure["chain_index"] == 2


def test_missing_proposal_entry_is_reported(world: World) -> None:
    with api_client() as client:
        make_activity(client, world)

    async def sneak_in(session: AsyncSession) -> None:
        agent_id = await session.scalar(
            text("SELECT id FROM reinly.agents WHERE tenant_id = :t LIMIT 1"),
            {"t": world.tenant_id},
        )
        now = datetime.now(UTC)
        session.add(
            Action(
                id=new_id("act"),
                tenant_id=world.tenant_id,
                agent_id=agent_id,
                type="file_read",
                resource="file:workspace:y",
                status="proposed",
                enforcement_mode="gateway",
                action_hash="sha256:" + "1" * 64,
                canonical_action={},
                context={},
                delegation_chain=[],
                auto_execute_on_approval=False,
                received_at=now,
                updated_at=now,
            )
        )

    run_db(sneak_in)
    seal_tenant_fully(world.tenant_id)
    result = verify(world.tenant_id)
    assert result.checks["completeness"] is False
    assert result.checks["chain"] is True


# ------------------------------------------------------------------ API


def test_query_export_and_verify_endpoints(world: World) -> None:
    with api_client() as client:
        action_id = make_activity(client, world)
        auditor = admin_headers(client, world, "auditor")
        approver = admin_headers(client, world, "approver")

        page = client.get("/v1/audit", params={"subject_id": action_id}, headers=auditor)
        assert page.status_code == 200, page.text
        assert_matches("AuditPage", page)
        events = [e["event_type"] for e in page.json()["items"]]
        assert events[-1] == "action.proposed"  # newest first
        actions_only = client.get("/v1/audit", params={"event_type": "action.*"}, headers=auditor)
        assert {e["event_type"].split(".")[0] for e in actions_only.json()["items"]} == {"action"}
        first = client.get("/v1/audit", params={"limit": 1}, headers=auditor).json()
        assert first["next_cursor"]
        second = client.get(
            "/v1/audit", params={"limit": 1, "cursor": first["next_cursor"]}, headers=auditor
        ).json()
        assert second["items"][0]["occurred_at"] <= first["items"][0]["occurred_at"]
        assert_problem(client.get("/v1/audit", headers=approver), 403, "FORBIDDEN")

        window = {
            "from": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            "to": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }
        jsonl = client.get(
            "/v1/audit/export", params={"format": "jsonl", **window}, headers=auditor
        )
        assert jsonl.status_code == 200, jsonl.text
        assert jsonl.headers["content-type"].startswith("application/x-ndjson")
        lines = [json.loads(line) for line in jsonl.text.splitlines()]
        assert any(line["subject_id"] == action_id for line in lines)
        exported = client.get(
            "/v1/audit/export", params={"format": "csv", **window}, headers=auditor
        )
        assert exported.headers["content-type"].startswith("text/csv")
        rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert rows
        assert {"chain_index", "event_type", "hash", "data"} <= set(rows[0])
        assert_problem(
            client.get(
                "/v1/audit/export",
                params={"format": "csv", "from": window["to"], "to": window["from"]},
                headers=auditor,
            ),
            422,
            "VALIDATION_ERROR",
        )
        recent = client.get("/v1/audit", params={"event_type": "audit.exported"}, headers=auditor)
        assert len(recent.json()["items"]) >= 2

        seal_tenant_fully(world.tenant_id)
        started = client.post("/v1/audit/verify", headers=auditor)
        assert started.status_code == 202, started.text
        assert_matches("AuditVerifyJob", started)
        job_id = started.json()["job_id"]
        job: dict[str, Any] = {}
        for _ in range(100):
            job = client.get(f"/v1/audit/verify/{job_id}", headers=auditor).json()
            if job["status"] in ("passed", "failed"):
                break
            time.sleep(0.05)
        assert job["status"] == "passed", job
        assert job["checks"]["chain"] is True
        assert_problem(
            client.get(f"/v1/audit/verify/vrf_{'0' * 26}", headers=auditor), 404, "NOT_FOUND"
        )


def test_partitions_and_retention_listing() -> None:
    async def inner() -> tuple[int, list[str]]:
        engine = create_engine(SETTINGS)
        try:
            container = Container(settings=SETTINGS, session_factory=create_session_factory(engine))
            created = await ensure_partitions(container)
            async with create_session_factory(engine)() as session:
                return created, await expired_partitions(session, 365)
        finally:
            await engine.dispose()

    created, expired = asyncio.run(inner())
    assert created == 0  # the migration already created the upcoming months
    assert expired == []  # nothing is a year old in a fresh database
