"""Risk configuration API and risk scoring in simulation against PostgreSQL (Phase 7)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.audit.models import AuditLog
from reinly_server.risk.config import default_content
from reinly_server.risk.models import RiskConfigVersion

from .auth_helpers import assert_matches, assert_problem, run_db
from .test_policies import Setup, file_read, register, setup, simulate

__all__ = ["setup"]  # the fixture, shared with the policy tests


def put_config(s: Setup, content: dict[str, Any], version: str = "1", **extra: Any) -> Any:
    headers = {**s.admin, "If-Match": f'"{version}"', **extra.pop("headers", {})}
    return s.client.put(
        "/v1/risk/config",
        json={"content": content, "change_note": "tuning", **extra},
        headers=headers,
    )


def test_default_config_is_served_to_every_admin_role(setup: Setup) -> None:
    for headers in (setup.admin, setup.approver, setup.auditor):
        response = setup.client.get("/v1/risk/config", headers=headers)
        assert response.status_code == 200, response.text
        assert_matches("RiskConfigVersion", response)
        assert response.json()["version"] == 1
        assert response.json()["content"] == default_content()
        assert response.headers["ETag"] == '"1"'
    assert_problem(setup.client.get("/v1/risk/config"), 401, "AUTH_INVALID_CREDENTIALS")


def test_update_creates_versions_and_an_audit_entry(setup: Setup) -> None:
    content = copy.deepcopy(default_content())
    content["spec"]["thresholds"] = {"medium": 25, "high": 65}
    response = put_config(setup, content)
    assert response.status_code == 200, response.text
    assert_matches("RiskConfigVersion", response)
    body = response.json()
    assert body["version"] == 2
    assert body["content"]["spec"]["thresholds"] == {"medium": 25, "high": 65}
    assert body["content"]["metadata"]["version"] == 2
    assert body["created_by"] == setup.world.users["superadmin"].user_id
    assert setup.client.get("/v1/risk/config", headers=setup.auditor).json()["version"] == 2

    async def rows(session: AsyncSession) -> tuple[list[int], list[dict[str, Any]]]:
        versions = await session.scalars(
            select(RiskConfigVersion.version)
            .where(RiskConfigVersion.tenant_id == setup.world.tenant_id)
            .order_by(RiskConfigVersion.version)
        )
        audits = await session.scalars(
            select(AuditLog.data).where(
                AuditLog.tenant_id == setup.world.tenant_id,
                AuditLog.event_type == "risk_config.changed",
            )
        )
        return list(versions), list(audits)

    versions, audits = run_db(rows)
    assert versions == [1, 2]  # the default is kept as version 1
    assert audits == [{"from_version": 1, "to_version": 2, "change_note": "tuning"}]


def test_stale_if_match_is_a_conflict(setup: Setup) -> None:
    assert put_config(setup, default_content()).status_code == 200
    assert_problem(put_config(setup, default_content(), version="1"), 409, "CONFLICT")
    assert put_config(setup, default_content(), version="2").status_code == 200


def test_invalid_config_is_refused_and_nothing_changes(setup: Setup) -> None:
    content = copy.deepcopy(default_content())
    content["spec"]["thresholds"] = {"medium": 90, "high": 10}
    content["spec"]["rules"][0]["feature"] = "made.up"
    response = put_config(setup, content)
    assert_problem(response, 422, "VALIDATION_ERROR")
    pointers = {e["pointer"] for e in response.json()["errors"]}
    assert {"/content/spec/thresholds", "/content/spec/rules/0"} <= pointers
    assert setup.client.get("/v1/risk/config", headers=setup.admin).json()["version"] == 1
    assert_problem(
        setup.client.put("/v1/risk/config", json={"content": {}, "change_note": "x"},
                         headers=setup.admin),
        422, "VALIDATION_ERROR",
    )  # fmt: skip


def test_only_superadmins_change_the_config(setup: Setup) -> None:
    response = setup.client.put(
        "/v1/risk/config",
        json={"content": default_content(), "change_note": "x"},
        headers={**setup.approver, "If-Match": '"1"'},
    )
    assert_problem(response, 403, "FORBIDDEN")


def test_simulation_shows_the_risk_score_and_explanation(setup: Setup) -> None:
    developer = register(setup, roles=["developer"])["agent_id"]
    result = simulate(setup, developer, file_read("src/app.py"))
    explanation = result["risk_explanation"]
    assert explanation["available"] is True
    assert explanation["risk_config_version"] == 1
    assert explanation["base"] == {"type": "file_read", "points": 5}
    assert explanation["permission"] == {"has_permission": True, "outside_agent_roles": False}
    assert result["decision"]["risk_score"] == explanation["score"]
    assert (result["decision"]["outcome"], result["decision"]["category"]) == ("allow", "LOW")

    secrets = simulate(setup, developer, file_read(".env"))["decision"]
    assert secrets["category"] in ("HIGH", "PROHIBITED")  # the floor, or a pack deny
    assert secrets["outcome"] != "allow"


def test_risk_raises_a_policy_allow_and_follows_config_changes(setup: Setup) -> None:
    developer = register(setup, roles=["developer"])["agent_id"]
    assert simulate(setup, developer, file_read("src/app.py"))["decision"]["outcome"] == "allow"
    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = 40
    assert put_config(setup, content).status_code == 200
    result = simulate(setup, developer, file_read("src/app.py"))
    decision, explanation = result["decision"], result["risk_explanation"]
    # 40 base points, plus whatever the tenant's labels add (e.g. sensitivity of the root)
    groups = sum(g["points"] for g in explanation["groups"])
    assert explanation["base"]["points"] == 40
    assert decision["risk_score"] == 40 + groups
    assert (decision["outcome"], decision["category"]) == ("require_approval", "MEDIUM")


def test_a_scoring_failure_blocks(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    from reinly_server.risk import features

    def broken(_: Any) -> dict[str, Any]:
        raise RuntimeError("extractor bug")

    monkeypatch.setattr(features, "EXTRACTORS", [*features.EXTRACTORS, broken])
    developer = register(setup, roles=["developer"])["agent_id"]
    result = simulate(setup, developer, file_read("src/app.py"))
    assert result["risk_explanation"] == {
        "available": False,
        "error": "RuntimeError",
        "permission": {"has_permission": True, "outside_agent_roles": False},
    }
    decision = result["decision"]
    assert (decision["outcome"], decision["category"], decision["reason_code"]) == (
        "deny",
        "PROHIBITED",
        "GOVERNANCE_ERROR",
    )
