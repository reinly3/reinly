"""Policy CRUD, versions, roles, simulation and import/export against PostgreSQL (Phase 6)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.models import AuditLog
from reinly_server.core.ids import new_id
from reinly_server.events.models import OutboxEvent
from reinly_server.policies.documents import parse_documents
from reinly_server.policies.models import ResourceLabel

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    assert_problem,
    bearer,
    login,
    make_world,
    run_db,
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


def policy_yaml(name: str = "no-reports", effect: str = "deny", **spec: Any) -> str:
    rule: dict[str, Any] = {
        "id": "rule-1",
        "effect": effect,
        "actions": ["file_read"],
        "match": {"resources": ["file:workspace:reports/**"]},
        "message": "Reports are off limits.",
    }
    return yaml.safe_dump(
        {
            "apiVersion": "reinly.dev/v1",
            "kind": "Policy",
            "metadata": {"name": name},
            "spec": {"rules": [rule], **spec},
        }
    )


def file_read(path: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }


def register(s: Setup, **body: Any) -> dict[str, Any]:
    response = s.client.post("/v1/agents", json={"name": s.world.name(), **body}, headers=s.admin)
    assert response.status_code == 201, response.text
    agent: dict[str, Any] = response.json()["agent"]
    return agent


def check_document(response: Any) -> dict[str, Any]:
    """PolicyDocument (its content is checked separately against policy.schema.json)."""
    body: dict[str, Any] = response.json()
    assert parse_documents(yaml.safe_dump(body["content"]), single=True).ok
    assert body["policy_id"].startswith("pol_")
    return body


# ------------------------------------------------------------------ default pack and roles


def test_new_tenants_start_with_the_default_pack(setup: Setup) -> None:
    response = setup.client.get("/v1/policies", headers=setup.auditor)
    assert response.status_code == 200
    names = {(d["kind"], d["name"]) for d in response.json()}
    assert ("Role", "developer") in names
    assert ("Policy", "baseline-prohibited") in names
    assert len(names) == 7
    assert {d["policy_set_version"] for d in response.json()} == {1}
    roles = setup.client.get("/v1/policies", params={"kind": "Role"}, headers=setup.auditor)
    assert {d["kind"] for d in roles.json()} == {"Role"}


def test_roles_on_registration_and_replacement(setup: Setup) -> None:
    parent = register(setup, roles=["read-only"])
    assert parent["roles"] == ["read-only"]
    child = register(setup, parent_id=parent["agent_id"])
    url = f"/v1/agents/{child['agent_id']}/roles"
    response = setup.client.put(url, json={"roles": ["developer", "ops"]}, headers=setup.admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["agent"]["roles"] == ["developer", "ops"]
    assert body["warnings"]  # the parent holds neither role
    assert_matches(
        "Agent", setup.client.get(f"/v1/agents/{child['agent_id']}", headers=setup.admin)
    )
    assert_problem(
        setup.client.put(url, json={"roles": ["ghost"]}, headers=setup.admin),
        422,
        "VALIDATION_ERROR",
    )
    assert_problem(
        setup.client.put(url, json={"roles": ["developer"]}, headers=setup.approver),
        403,
        "FORBIDDEN",
    )
    listed = setup.client.get("/v1/agents", params={"q": child["name"]}, headers=setup.admin)
    assert listed.json()["items"][0]["roles"] == ["developer", "ops"]


# ------------------------------------------------------------------ CRUD and versions


def test_create_update_rollback_delete(setup: Setup) -> None:
    created = setup.client.post(
        "/v1/policies",
        json={"source_yaml": policy_yaml(), "change_note": "first"},
        headers=setup.admin,
    )
    assert created.status_code == 201, created.text
    doc = check_document(created)
    assert (doc["version"], doc["policy_set_version"]) == (1, 2)
    policy_id = doc["policy_id"]
    url = f"/v1/policies/{policy_id}"
    assert_problem(
        setup.client.post("/v1/policies", json={"source_yaml": policy_yaml()}, headers=setup.admin),
        409,
        "CONFLICT",
    )

    stale = setup.client.put(
        url, json={"source_yaml": policy_yaml(effect="require_approval")},
        headers={**setup.admin, "If-Match": "7"},
    )  # fmt: skip
    assert_problem(stale, 409, "CONFLICT")
    updated = setup.client.put(
        url, json={"source_yaml": policy_yaml(effect="require_approval")},
        headers={**setup.admin, "If-Match": "1"},
    )  # fmt: skip
    assert updated.status_code == 200, updated.text
    assert check_document(updated)["version"] == 2
    renamed = setup.client.put(
        url,
        json={"source_yaml": policy_yaml(name="other")},
        headers={**setup.admin, "If-Match": "2"},
    )
    assert_problem(renamed, 422, "VALIDATION_ERROR")

    rolled = setup.client.post(
        f"{url}/rollback", json={"to_version": 1, "change_note": "undo"}, headers=setup.admin
    )
    assert rolled.status_code == 200, rolled.text
    body = check_document(rolled)
    assert body["version"] == 3
    assert body["content"]["spec"]["rules"][0]["effect"] == "deny"

    versions = setup.client.get(f"{url}/versions", headers=setup.auditor).json()
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert versions[-1]["change_note"] == "first"

    assert setup.client.delete(url, headers=setup.admin).status_code == 204
    assert_problem(setup.client.get(url, headers=setup.admin), 404, "NOT_FOUND")
    names = {d["name"] for d in setup.client.get("/v1/policies", headers=setup.admin).json()}
    assert "no-reports" not in names

    async def audit(session: AsyncSession) -> tuple[int, int]:
        changes = await session.scalars(
            select(AuditLog).where(
                AuditLog.tenant_id == setup.world.tenant_id, AuditLog.event_type == "policy.changed"
            )
        )
        events = await session.scalars(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == setup.world.tenant_id,
                OutboxEvent.event_type == "policy.changed",
            )
        )
        return len(changes.all()), len(events.all())

    audited, announced = run_db(audit)
    assert audited == 5  # pack install, create, update, rollback, delete
    assert announced == 4  # user changes only


def test_invalid_policies_are_refused(setup: Setup) -> None:
    bad_regex = policy_yaml().replace(
        "match:\n      resources:", "match:\n      commands: ['(?=x)']\n      resources:"
    )
    for source in (
        "not: [valid",
        policy_yaml(name="Bad Name"),
        bad_regex,
        policy_yaml(scope={"roles": ["ghost"]}),
        policy_yaml() + "---\n" + policy_yaml(name="second"),
    ):
        response = setup.client.post(
            "/v1/policies", json={"source_yaml": source}, headers=setup.admin
        )
        assert_problem(response, 422, "POLICY_INVALID")


def test_roles_in_use_cannot_be_deleted(setup: Setup) -> None:
    register(setup, roles=["restricted"])
    roles = setup.client.get("/v1/policies", params={"kind": "Role"}, headers=setup.admin).json()
    restricted = next(r for r in roles if r["name"] == "restricted")
    assert_problem(
        setup.client.delete(f"/v1/policies/{restricted['policy_id']}", headers=setup.admin),
        409,
        "CONFLICT",
    )


def test_policy_rbac(setup: Setup) -> None:
    for headers in (setup.approver, setup.auditor):
        assert_problem(
            setup.client.post("/v1/policies", json={"source_yaml": policy_yaml()}, headers=headers),
            403,
            "FORBIDDEN",
        )
    assert setup.client.get("/v1/policies/export", headers=setup.auditor).status_code == 200
    assert_problem(
        setup.client.get("/v1/policies/export", headers=setup.approver), 403, "FORBIDDEN"
    )
    validate = {"source_yaml": policy_yaml()}
    assert (
        setup.client.post(
            "/v1/policies/validate", json=validate, headers=setup.approver
        ).status_code
        == 200
    )
    assert_problem(
        setup.client.post("/v1/policies/validate", json=validate, headers=setup.auditor),
        403,
        "FORBIDDEN",
    )


# ------------------------------------------------------------------ validate, simulate


def test_validate_reports_errors_and_warnings(setup: Setup) -> None:
    ok = setup.client.post(
        "/v1/policies/validate",
        json={"source_yaml": policy_yaml(enforcement="dry_run")},
        headers=setup.admin,
    )
    assert ok.status_code == 200
    assert_matches("PolicyValidationResult", ok)
    assert ok.json()["valid"] is True
    assert [w["code"] for w in ok.json()["warnings"]] == ["DRY_RUN_ACTIVE"]
    bad = setup.client.post(
        "/v1/policies/validate", json={"source_yaml": "kind: Policy"}, headers=setup.admin
    )
    assert bad.json()["valid"] is False
    assert bad.json()["errors"]


def simulate(s: Setup, agent_id: str, action: dict[str, Any], **extra: Any) -> dict[str, Any]:
    response = s.client.post(
        "/v1/policies/simulate",
        json={"agent_id": agent_id, "action": action, **extra},
        headers=s.approver,
    )
    assert response.status_code == 200, response.text
    assert_matches("SimulateResult", response)
    body: dict[str, Any] = response.json()
    return body


def test_simulate_against_current_and_draft_sets(setup: Setup) -> None:
    developer = register(setup, roles=["developer"])["agent_id"]
    shell = {
        "schema_version": "1.0",
        "type": "terminal_exec",
        "target": {"kind": "terminal", "sandbox": "default"},
        "parameters": {"shell": "rm -rf /"},
    }
    denied = simulate(setup, developer, shell)["decision"]
    assert (denied["outcome"], denied["category"], denied["reason_code"]) == (
        "deny",
        "PROHIBITED",
        "POLICY_DENIED",
    )
    assert denied["matched_rules"][0]["rule_id"] == "deny-destructive-root"

    allowed = simulate(setup, developer, file_read("reports/q1.csv"))
    assert allowed["decision"]["outcome"] == "allow"
    assert allowed["resource"] == "file:workspace:reports/q1.csv"
    # Phase 7: simulation now includes the real risk score (Phase 6 returned a placeholder).
    assert allowed["risk_explanation"]["available"] is True
    assert allowed["decision"]["risk_score"] == allowed["risk_explanation"]["score"]

    draft = simulate(
        setup, developer, file_read("reports/q1.csv"), draft_source_yaml=policy_yaml()
    )["decision"]
    assert (draft["outcome"], draft["matched_rules"][0]["rule_id"]) == ("deny", "rule-1")
    observed = simulate(
        setup, developer, file_read("reports/q1.csv"),
        draft_source_yaml=policy_yaml(enforcement="dry_run"),
    )  # fmt: skip
    assert observed["decision"]["outcome"] == "allow"
    assert observed["dry_run_matches"][0]["rule_id"] == "rule-1"

    advisory = simulate(
        setup, developer,
        {**file_read("x"), "type": "file_write", "parameters": {"content": "x"}},
        enforcement="advisory",
    )  # fmt: skip
    assert advisory["decision"]["outcome"] == "require_approval"

    nobody = register(setup)["agent_id"]
    assert simulate(setup, nobody, file_read("a.py"))["decision"]["reason_code"] == "NO_PERMISSION"
    response = setup.client.post(
        "/v1/policies/simulate",
        json={"agent_id": new_id("agt"), "action": file_read("a.py")},
        headers=setup.approver,
    )
    assert_problem(response, 404, "NOT_FOUND")


def test_resource_labels_feed_policies(setup: Setup) -> None:
    developer = register(setup, roles=["developer"])["agent_id"]

    async def label(session: AsyncSession) -> None:
        session.add(
            ResourceLabel(
                id=new_id("rsl"),
                tenant_id=setup.world.tenant_id,
                pattern="file:workspace:prod/**",
                environment="production",
                sensitivity="confidential",
                priority=100,
            )
        )

    run_db(label)
    decision = simulate(setup, developer, file_read("prod/config.yaml"))["decision"]
    assert decision["outcome"] == "require_flagged_approval"
    assert decision["category"] == "HIGH"
    assert decision["matched_rules"][0]["rule_id"] == "approve-production"


# ------------------------------------------------------------------ import / export


def test_export_and_import(setup: Setup) -> None:
    exported = setup.client.get("/v1/policies/export", headers=setup.admin)
    assert exported.headers["content-type"].startswith("application/yaml")
    documents = list(yaml.safe_load_all(exported.text))
    assert len(documents) == 7

    merged = setup.client.post(
        "/v1/policies/import",
        json={"source_yaml": policy_yaml(enforcement="dry_run"), "mode": "merge"},
        headers=setup.admin,
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["valid"] is True
    assert len(setup.client.get("/v1/policies", headers=setup.admin).json()) == 8

    first_version = setup.client.get(
        "/v1/policies/export", params={"version": 1}, headers=setup.admin
    )
    assert len(list(yaml.safe_load_all(first_version.text))) == 7

    keep_roles = "---\n".join(yaml.safe_dump(d) for d in documents if d["kind"] == "Role")
    replaced = setup.client.post(
        "/v1/policies/import",
        json={"source_yaml": keep_roles, "mode": "replace", "change_note": "roles only"},
        headers=setup.admin,
    )
    assert replaced.status_code == 200, replaced.text
    kinds = {d["kind"] for d in setup.client.get("/v1/policies", headers=setup.admin).json()}
    assert kinds == {"Role"}
    assert_problem(
        setup.client.post(
            "/v1/policies/import",
            json={"source_yaml": "nope: [", "mode": "merge"},
            headers=setup.admin,
        ),
        422,
        "POLICY_INVALID",
    )
