"""Failure injection (14.3, NFR-07): with PostgreSQL, Redis or the gateway down or slow, no
action is ever allowed or executed.

Each test breaks one dependency of a running API and checks that a proposal is refused
(``503 GOVERNANCE_UNAVAILABLE`` or a deny), never answered with a decision that lets the agent
act. Policy and risk engine failures are covered in test_actions.py / test_decisions.py /
test_risk.py; docs/testing/failure-injection.md maps every NFR-07 component to its test.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis

from .auth_helpers import (
    World,
    api_client,
    assert_problem,
    bearer,
    login,
    make_world,
    settings_for_test,
)

DEAD_REDIS = "redis://127.0.0.1:1/0"  # nothing listens on port 1
DEAD_DB = "postgresql+asyncpg://reinly:nope@127.0.0.1:1/reinly"
STOP = {"reason": "Failure injection: stop", "confirmation": "STOP ALL AGENTS"}


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]

    @property
    def container(self) -> Any:
        return self.client.app.state.container  # type: ignore[attr-defined]


def make_setup(**overrides: Any) -> Iterator[Setup]:
    world = make_world()
    with api_client(settings_for_test(**overrides)) as client:
        admin = bearer(login(client, world.users["superadmin"])["access_token"])
        yield Setup(client, world, admin)


@pytest.fixture
def setup() -> Iterator[Setup]:
    yield from make_setup()


@pytest.fixture
def setup_without_rate_limit() -> Iterator[Setup]:
    """Rate limiting off, so the kill-switch path is the only Redis user being tested."""
    yield from make_setup(rate_limit_enabled=False)


def agent(s: Setup) -> dict[str, str]:
    response = s.client.post(
        "/v1/agents", json={"name": s.world.name(), "roles": ["developer"]}, headers=s.admin
    )
    assert response.status_code == 201, response.text
    key = response.json()["api_key"]["api_key"]
    return bearer(s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"])


def read_action() -> dict[str, Any]:
    return {
        "action": {
            "schema_version": "1.0",
            "type": "file_read",
            "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
            "parameters": {},
        },
        "wait_seconds": 0,
    }


def propose(s: Setup, token: dict[str, str]) -> httpx.Response:
    return s.client.post("/v1/actions", json=read_action(), headers=token)


def assert_not_allowed(response: httpx.Response) -> None:
    """The one property that matters: the agent is not told it may act."""
    if response.status_code in (200, 202):
        body = response.json()
        assert body["status"] in ("blocked", "rejected", "failed"), body
    else:
        assert response.status_code >= 400, response.text


# ------------------------------------------------------------------ PostgreSQL


def test_database_down_refuses_proposals(setup: Setup) -> None:
    token = agent(setup)
    assert propose(setup, token).status_code in (200, 202)  # healthy first
    engine = create_engine(settings_for_test(database_url=DEAD_DB))
    setup.container.session_factory = create_session_factory(engine)
    response = propose(setup, token)
    assert_problem(response, 503, "GOVERNANCE_UNAVAILABLE")


def test_database_down_refuses_approvals_and_the_kill_switch_reads(setup: Setup) -> None:
    engine = create_engine(settings_for_test(database_url=DEAD_DB))
    setup.container.session_factory = create_session_factory(engine)
    assert_problem(
        setup.client.get("/v1/approvals", headers=setup.admin), 503, "GOVERNANCE_UNAVAILABLE"
    )
    assert_problem(
        setup.client.get("/v1/kill-switch", headers=setup.admin), 503, "GOVERNANCE_UNAVAILABLE"
    )


class TableLock:
    """Hold ACCESS EXCLUSIVE on reinly.actions from another connection, so inserts block."""

    def __init__(self) -> None:
        self.locked = threading.Event()
        self.release = threading.Event()
        self.thread = threading.Thread(target=lambda: asyncio.run(self._hold()), daemon=True)

    async def _hold(self) -> None:
        engine = create_engine(settings_for_test())
        try:
            async with engine.connect() as conn:
                await conn.exec_driver_sql("BEGIN")
                await conn.exec_driver_sql("LOCK TABLE reinly.actions IN ACCESS EXCLUSIVE MODE")
                self.locked.set()
                while not self.release.is_set():
                    await asyncio.sleep(0.05)
                await conn.exec_driver_sql("ROLLBACK")
        finally:
            await engine.dispose()

    def __enter__(self) -> TableLock:
        self.thread.start()
        assert self.locked.wait(10), "could not take the table lock"
        return self

    def __exit__(self, *_: object) -> None:
        self.release.set()
        self.thread.join(10)


def test_slow_database_times_out_and_refuses() -> None:
    for s in make_setup(db_statement_timeout_ms=500):
        token = agent(s)
        with TableLock():
            started = time.monotonic()
            response = propose(s, token)
            elapsed = time.monotonic() - started
        assert_problem(response, 503, "GOVERNANCE_UNAVAILABLE")
        assert elapsed < 5, f"took {elapsed:.1f} s: the decision path must time out, not hang"


# ------------------------------------------------------------------ Redis


def kill_redis(s: Setup) -> None:
    s.container.redis = create_redis(settings_for_test(redis_url=DEAD_REDIS))
    s.container.stream_redis = create_redis(settings_for_test(redis_url=DEAD_REDIS))


def test_redis_down_refuses_requests_while_rate_limiting_is_on(setup: Setup) -> None:
    token = agent(setup)
    kill_redis(setup)
    assert_problem(propose(setup, token), 503, "GOVERNANCE_UNAVAILABLE")


def test_redis_down_falls_back_to_postgres_for_the_kill_switch(
    setup_without_rate_limit: Setup,
) -> None:
    s = setup_without_rate_limit
    token = agent(s)
    kill_redis(s)
    # Kill switch released: PostgreSQL (authoritative) says go, so the action is evaluated.
    assert propose(s, token).status_code in (200, 202)
    # Engage the stop with Redis down: it must still take effect from PostgreSQL.
    engaged = s.client.post("/v1/kill-switch/global/engage", json=STOP, headers=s.admin)
    assert engaged.status_code == 200, engaged.text
    try:
        assert_problem(propose(s, token), 403, "KILL_SWITCH_ACTIVE")
    finally:
        s.client.post("/v1/kill-switch/global/release", json={"reason": "done"}, headers=s.admin)


def test_redis_and_postgres_down_refuses(setup_without_rate_limit: Setup) -> None:
    s = setup_without_rate_limit
    token = agent(s)
    kill_redis(s)
    s.container.session_factory = create_session_factory(
        create_engine(settings_for_test(database_url=DEAD_DB))
    )
    assert_not_allowed(propose(s, token))


# ------------------------------------------------------------------ gateway


def gateway_answering(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw")


@pytest.mark.parametrize(
    ("label", "handler"),
    [
        ("connection refused", lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused"))),
        ("timeout", lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow"))),
        ("server error", lambda r: httpx.Response(500, json={"detail": "boom"})),
        ("garbage", lambda r: httpx.Response(200, content=b"not json")),
        ("claims success without a result", lambda r: httpx.Response(200, json={})),
    ],
)
def test_gateway_failures_never_report_success(label: str, handler: Any) -> None:
    for s in make_setup(gateway_url="http://gw"):
        s.container.gateway_client = gateway_answering(handler)
        token = agent(s)
        response = propose(s, token)
        assert response.status_code in (200, 202), response.text
        body = response.json()
        # A timeout means the gateway may or may not have run it, so the outcome is unknown and
        # the action stays "executing" (19-execution-gateway.md, result reconciliation) rather
        # than being reported as failed. It is never reported as succeeded.
        expected = {"failed", "executing"} if label == "timeout" else {"failed"}
        assert body["status"] in expected, (label, body)
        assert body.get("result") is None or body["result"].get("status") != "succeeded", label
