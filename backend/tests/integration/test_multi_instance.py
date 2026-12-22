"""Horizontal scaling (task 18.10): two API processes sharing PostgreSQL and Redis.

Starts two real uvicorn processes (not two apps in one process, so nothing is shared
through module-level caches) and checks that a client can use either one for any step:

* tokens issued by one instance are accepted by the other;
* a configuration change made through one instance decides the next proposal on the other;
* an approval given on one instance releases the action proposed on the other;
* the kill switch engaged on one instance stops agents on the other within 2 seconds;
* with both audit sealers running, concurrent proposals leave one valid hash chain.
"""

from __future__ import annotations

import concurrent.futures
import copy
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from reinly_server.risk.config import default_content

from .auth_helpers import World, bearer, make_world

STOP = {"reason": "Scaling test: stop", "confirmation": "STOP ALL AGENTS"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Instance:
    url: str
    process: subprocess.Popen[bytes]

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.url, timeout=10)


def _start(port: int) -> subprocess.Popen[bytes]:
    env = {**os.environ, "REINLY_ENV": "test", "REINLY_HTTP_PORT": str(port)}
    env.setdefault("REINLY_LOGIN_ATTEMPTS_PER_MINUTE", "1000")
    return subprocess.Popen(  # noqa: S603 - our own interpreter and module
        [sys.executable, "-m", "uvicorn", "reinly_server.main:create_app", "--factory",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )  # fmt: skip


@pytest.fixture(scope="module")
def instances() -> Iterator[tuple[Instance, Instance]]:
    started = []
    try:
        for _ in range(2):
            port = _free_port()
            started.append(Instance(f"http://127.0.0.1:{port}", _start(port)))
        deadline = time.monotonic() + 30
        for instance in started:
            while True:
                if instance.process.poll() is not None:
                    stderr = instance.process.stderr.read() if instance.process.stderr else b""
                    pytest.fail(f"API instance exited: {stderr.decode()[-2000:]}")
                try:
                    if httpx.get(instance.url + "/healthz", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    pytest.fail("API instance did not start")
                time.sleep(0.2)
        yield started[0], started[1]
    finally:
        for instance in started:
            instance.process.terminate()
        for instance in started:
            try:
                instance.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                instance.process.kill()


@dataclass
class Cluster:
    a: httpx.Client
    b: httpx.Client
    world: World
    admin: dict[str, str]
    approver: dict[str, str]


@pytest.fixture
def cluster(instances: tuple[Instance, Instance]) -> Iterator[Cluster]:
    world = make_world()
    with instances[0].client() as a, instances[1].client() as b:

        def login(client: httpx.Client, role: str) -> dict[str, str]:
            person = world.users[role]
            reply = client.post(
                "/v1/admin/auth/login", json={"email": person.email, "password": person.password}
            )
            assert reply.status_code == 200, reply.text
            return bearer(reply.json()["access_token"])

        yield Cluster(a, b, world, login(a, "superadmin"), login(b, "approver"))


def read() -> dict[str, Any]:
    return {"schema_version": "1.0", "type": "file_read",
            "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
            "parameters": {}}  # fmt: skip


def new_agent(c: Cluster, create_on: httpx.Client, token_on: httpx.Client) -> dict[str, str]:
    body = {"name": c.world.name(), "roles": ["developer"]}
    created = create_on.post("/v1/agents", json=body, headers=c.admin)
    assert created.status_code == 201, created.text
    key = created.json()["api_key"]["api_key"]
    token = token_on.post("/v1/auth/token", headers=bearer(key))
    assert token.status_code == 200, token.text
    return bearer(token.json()["access_token"])


def propose(client: httpx.Client, headers: dict[str, str]) -> httpx.Response:
    return client.post("/v1/actions", json={"action": read(), "wait_seconds": 0}, headers=headers)


def test_any_step_can_go_to_either_instance(cluster: Cluster) -> None:
    c = cluster
    agent = new_agent(c, create_on=c.b, token_on=c.a)  # admin token from A works on B
    assert propose(c.b, agent).json()["status"] == "approved"

    content = copy.deepcopy(default_content())
    content["spec"]["base_by_type"]["file_read"] = 40
    changed = c.a.put(
        "/v1/risk/config", json={"content": content, "change_note": "scaling test"},
        headers={**c.admin, "If-Match": '"1"'},
    )  # fmt: skip
    assert changed.status_code == 200, changed.text
    pending = propose(c.b, agent).json()  # B sees A's change at once
    assert pending["status"] == "pending_approval"

    approval_id = pending["approval"]["approval_id"]
    voted = c.a.post(
        f"/v1/approvals/{approval_id}/approve", json={"reason": "ok from A"}, headers=c.admin
    )
    assert voted.status_code == 200, voted.text
    status = c.b.get(f"/v1/actions/{pending['action_id']}", headers=agent).json()
    assert status["status"] == "approved"


def test_the_kill_switch_reaches_the_other_instance_within_two_seconds(cluster: Cluster) -> None:
    c = cluster
    agent = new_agent(c, create_on=c.a, token_on=c.b)
    assert propose(c.b, agent).status_code == 200
    engaged = c.a.post("/v1/kill-switch/global/engage", json=STOP, headers=c.admin)
    assert engaged.status_code == 200, engaged.text
    started = time.monotonic()
    try:
        while True:
            reply = propose(c.b, agent)
            if reply.status_code == 403:
                assert reply.json()["code"] == "KILL_SWITCH_ACTIVE"
                break
            assert time.monotonic() - started < 2.0, "B still accepted proposals after 2 s"
            time.sleep(0.05)
    finally:
        released = c.b.post(
            "/v1/kill-switch/global/release", json={"reason": "done"}, headers=c.admin
        )
        assert released.status_code == 200, released.text
    assert propose(c.a, agent).status_code == 200


def test_concurrent_proposals_on_both_leave_one_valid_chain(cluster: Cluster) -> None:
    c = cluster
    agents = [new_agent(c, create_on=c.a, token_on=c.a) for _ in range(4)]

    def burst(index: int) -> int:
        client = c.a if index % 2 else c.b
        return propose(client, agents[index % len(agents)]).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(burst, range(60)))
    assert set(codes) <= {200, 202}, codes

    auditor = c.admin
    job: dict[str, Any] = {}
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # both sealers are running; wait for them to catch up
        started = c.b.post("/v1/audit/verify", headers=auditor)
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        for _ in range(200):
            job = c.a.get(f"/v1/audit/verify/{job_id}", headers=auditor).json()
            if job["status"] in ("passed", "failed"):
                break
            time.sleep(0.05)
        if job["status"] == "passed" and not job.get("unsealed_entries"):
            break
        assert job["status"] != "failed", job
        time.sleep(1)
    assert job["status"] == "passed", job
