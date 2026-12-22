"""Tenant isolation across the whole API (task 18.13).

Tenant A gets one of everything that has an id in a URL (an agent and its key, a pending
action and its approval, a policy, a budget, an alert rule, an audit verification job).
Then tenant B's SuperAdmin, and tenant B's agent, call **every** id-bearing operation in
the API design with A's ids. Each call must answer 404 (not 403, which would confirm the
id exists), and afterwards A's objects must be exactly as they were. The list of
operations is read from the OpenAPI file, so a new endpoint is covered automatically.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from .auth_helpers import World, api_client, bearer, login, make_world
from .test_prompt_injection import OPENAPI, UNBUILT

STOP = {"reason": "isolation test", "confirmation": "STOP ALL AGENTS"}

BODIES: dict[tuple[str, str], dict[str, Any] | None] = {
    ("post", "/v1/actions/{action_id}/execute"): {},
    ("post", "/v1/actions/{action_id}/result"): {
        "status": "succeeded",
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
    },
    ("post", "/v1/actions/{action_id}/cancel"): {},
    ("patch", "/v1/agents/{agent_id}"): {"description": "changed by another tenant"},
    ("delete", "/v1/agents/{agent_id}"): {"reason": "another tenant"},
    ("post", "/v1/agents/{agent_id}/keys"): {},
    ("put", "/v1/agents/{agent_id}/roles"): {"roles": ["developer"]},
    ("post", "/v1/agents/{agent_id}/suspend"): {"reason": "another tenant"},
    ("post", "/v1/agents/{agent_id}/resume"): {"reason": "another tenant"},
    ("post", "/v1/approvals/{approval_id}/approve"): {"reason": "another tenant"},
    ("post", "/v1/approvals/{approval_id}/reject"): {"reason": "another tenant"},
    ("put", "/v1/policies/{policy_id}"): {
        "source_yaml": "apiVersion: reinly.dev/v1\nkind: Policy\nmetadata:\n  name: x\n"
        "spec:\n  rules:\n  - id: allow-all\n    effect: allow\n    actions: ['*']\n",
        "change_note": "another tenant",
    },
    ("post", "/v1/policies/{policy_id}/rollback"): {"to_version": 1, "change_note": "x"},
    ("put", "/v1/agents/{agent_id}/budget"): {"daily_usd": 1},
    ("patch", "/v1/alert-rules/{rule_id}"): {"enabled": False},
}


@dataclass
class Tenant:
    world: World
    admin: dict[str, str]
    agent: dict[str, str]
    ids: dict[str, str]


def file_read(path: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": path},
        "parameters": {},
    }


def _operations() -> list[tuple[str, str, frozenset[str]]]:
    spec = yaml.safe_load(OPENAPI.read_text())
    found = []
    for path, item in spec["paths"].items():
        if "{" not in path:
            continue
        for method, operation in item.items():
            if (
                method in ("get", "post", "put", "patch", "delete")
                and (method, path) not in UNBUILT
            ):
                schemes = frozenset(n for s in operation.get("security", []) for n in s)
                found.append((method, path, schemes))
    return found


OPERATIONS = _operations()


def _tenant(client: TestClient) -> Tenant:
    world = make_world()
    admin = bearer(login(client, world.users["superadmin"])["access_token"])
    created = client.post(
        "/v1/agents", json={"name": world.name(), "roles": ["developer"]}, headers=admin
    )
    assert created.status_code == 201, created.text
    body = created.json()
    key = body["api_key"]["api_key"]
    agent = bearer(client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"])
    return Tenant(world, admin, agent, {"agent_id": body["agent"]["agent_id"],
                                       "key_id": body["api_key"]["key_id"]})  # fmt: skip


@pytest.fixture
def tenants() -> Iterator[tuple[TestClient, Tenant, Tenant]]:
    with api_client() as client:
        a, b = _tenant(client), _tenant(client)
        content = client.get("/v1/risk/config", headers=a.admin).json()["content"]
        content["spec"]["base_by_type"]["file_read"] = 40
        changed = client.put(
            "/v1/risk/config", json={"content": content, "change_note": "pending"},
            headers={**a.admin, "If-Match": '"1"'},
        )  # fmt: skip
        assert changed.status_code == 200, changed.text
        read = file_read("a.txt")
        pending = client.post(
            "/v1/actions", json={"action": read, "wait_seconds": 0}, headers=a.agent
        ).json()
        assert pending["status"] == "pending_approval", pending
        a.ids.update(action_id=pending["action_id"], approval_id=pending["approval"]["approval_id"])
        policy = client.get("/v1/policies", headers=a.admin).json()[0]
        a.ids["policy_id"] = policy["policy_id"]
        budget = client.put(
            f"/v1/agents/{a.ids['agent_id']}/budget", json={"daily_usd": 5}, headers=a.admin
        )
        assert budget.status_code == 200, budget.text
        rule = client.post(
            "/v1/alert-rules", json={"name": "a-rule", "metric": "action_count", "threshold": 5},
            headers=a.admin,
        )  # fmt: skip
        assert rule.status_code == 201, rule.text
        a.ids["rule_id"] = rule.json()["id"]
        job = client.post("/v1/audit/verify", headers=a.admin)
        assert job.status_code == 202, job.text
        a.ids["job_id"] = job.json()["job_id"]
        yield client, a, b


def _snapshot(client: TestClient, a: Tenant) -> dict[str, Any]:
    ids = a.ids
    get = lambda path: client.get(path, headers=a.admin).json()  # noqa: E731
    agent_path = f"/v1/agents/{ids['agent_id']}"
    agent = get(f"/v1/agents/{ids['agent_id']}")
    return {
        "agent": (agent["status"], agent.get("description"), sorted(agent.get("roles", []))),
        "keys": [(k["key_id"], k.get("revoked_at")) for k in get(f"{agent_path}/keys")],
        "approval": get(f"/v1/approvals/{ids['approval_id']}")["status"],
        "action": get(f"/v1/actions/{ids['action_id']}")["status"],
        "policy": get(f"/v1/policies/{ids['policy_id']}")["version"],
        "budget": get(f"/v1/agents/{ids['agent_id']}/budget"),
        "rule": [r for r in get("/v1/alert-rules")["data"] if r["id"] == ids["rule_id"]],
    }  # fmt: skip


def test_every_id_operation_hides_other_tenants_objects(
    tenants: tuple[TestClient, Tenant, Tenant],
) -> None:
    client, a, b = tenants
    before = _snapshot(client, a)
    leaks = []
    for method, path, schemes in OPERATIONS:
        url = re.sub(r"\{(\w+)\}", lambda m: a.ids[m.group(1)], path)
        callers = []
        if "AdminToken" in schemes:
            callers.append(("admin", b.admin))
        if "AgentToken" in schemes:
            callers.append(("agent", b.agent))
        for who, headers in callers:
            body = BODIES.get((method, path))
            extra = (
                {"If-Match": '"1"'} if (method, path) == ("put", "/v1/policies/{policy_id}") else {}
            )
            reply = client.request(method.upper(), url, json=body, headers={**headers, **extra})
            if reply.status_code != 404:
                leaks.append((method, path, who, reply.status_code))
    assert leaks == [], leaks
    assert _snapshot(client, a) == before


def test_every_id_operation_is_covered() -> None:
    covered = {p for _, p, _ in OPERATIONS}
    params = {m for p in covered for m in re.findall(r"\{(\w+)\}", p)}
    assert params <= {"action_id", "agent_id", "key_id", "approval_id", "policy_id",
                      "job_id", "rule_id"}, params  # fmt: skip
    assert len(OPERATIONS) >= 25


def test_lists_show_only_the_callers_tenant(tenants: tuple[TestClient, Tenant, Tenant]) -> None:
    client, a, b = tenants
    lists = {  # path: (envelope, field in each item, which id of A)
        "/v1/agents": ("items", "agent_id", "agent_id"),
        "/v1/actions": ("items", "action_id", "action_id"),
        "/v1/approvals": ("items", "approval_id", "approval_id"),
        "/v1/alert-rules": ("data", "id", "rule_id"),
    }
    for path, (envelope, field, key) in lists.items():
        reply = client.get(path, headers=b.admin)
        assert reply.status_code == 200, (path, reply.text)
        seen = {item[field] for item in reply.json()[envelope]}
        assert a.ids[key] not in seen, path
        mine = client.get(path, headers=a.admin).json()[envelope]
        assert a.ids[key] in {item[field] for item in mine}, path  # positive control


def test_one_tenants_global_stop_does_not_stop_another(
    tenants: tuple[TestClient, Tenant, Tenant],
) -> None:
    client, a, b = tenants
    engaged = client.post("/v1/kill-switch/global/engage", json=STOP, headers=a.admin)
    assert engaged.status_code == 200, engaged.text
    try:
        read = file_read("b.txt")
        stopped = client.post("/v1/actions", json={"action": read}, headers=a.agent)
        assert stopped.status_code == 403
        assert client.post("/v1/actions", json={"action": read}, headers=b.agent).status_code == 200
    finally:
        client.post("/v1/kill-switch/global/release", json={"reason": "done"}, headers=a.admin)


def test_a_new_tenant_is_provisioned_with_the_cli(capsys: pytest.CaptureFixture[str]) -> None:
    import uuid

    from reinly_server.auth import cli as user_cli
    from reinly_server.tenancy import cli

    name = f"acme-{uuid.uuid4().hex[:8]}"
    assert cli.main(["create", "--name", name]) == 0
    assert capsys.readouterr().out.startswith("tenant_id=ten_")
    assert cli.main(["create", "--name", name]) == 1  # names are unique
    assert "already exists" in capsys.readouterr().err
    assert cli.main(["list"]) == 0
    assert name in capsys.readouterr().out
    email = f"admin-{name}@example.com"
    assert user_cli.main(["create-user", "--tenant", name, "--email", email,
                          "--role", "superadmin", "--name", "Acme admin"]) == 0  # fmt: skip
    password = capsys.readouterr().out.split("password=")[1].split()[0]
    with api_client() as client:
        login_reply = client.post(
            "/v1/admin/auth/login", json={"email": email, "password": password}
        )
        assert login_reply.status_code == 200, login_reply.text
        headers = bearer(login_reply.json()["access_token"])
        policies = client.get("/v1/policies", headers=headers).json()
        assert policies, "a new tenant starts with the default policy pack"
        assert client.get("/v1/agents", headers=headers).json()["items"] == []
