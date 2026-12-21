"""Dashboard read APIs (13.1.6 tenant feed SSE, 13.2.2 overview metrics)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.core.redis_client import create_redis
from reinly_server.events.service import feed_stream, publish_pending

from .auth_helpers import (
    World,
    api_client,
    assert_matches,
    assert_problem,
    bearer,
    login,
    make_world,
    settings_for_test,
)


@dataclass
class Setup:
    client: TestClient
    world: World
    admin: dict[str, str]
    auditor: dict[str, str]


@pytest.fixture
def setup() -> Iterator[Setup]:
    world = make_world()
    settings = settings_for_test(control_stream_block_ms=200, control_stream_max_s=2)
    with api_client(settings) as client:

        def headers(role: str) -> dict[str, str]:
            return bearer(login(client, world.users[role])["access_token"])

        yield Setup(client, world, headers("superadmin"), headers("auditor"))


def register(s: Setup) -> tuple[str, dict[str, str]]:
    response = s.client.post(
        "/v1/agents", json={"name": s.world.name(), "roles": ["developer"]}, headers=s.admin
    )
    assert response.status_code == 201, response.text
    created = response.json()
    key = created["api_key"]["api_key"]
    token = s.client.post("/v1/auth/token", headers=bearer(key)).json()["access_token"]
    return created["agent"]["agent_id"], bearer(token)


def propose_read(s: Setup, token: dict[str, str]) -> dict[str, Any]:
    action = {
        "schema_version": "1.0",
        "type": "file_read",
        "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
        "parameters": {},
    }
    response = s.client.post("/v1/actions", json={"action": action}, headers=token)
    assert response.status_code in (200, 201, 202), response.text
    body: dict[str, Any] = response.json()
    return body


def relay(tenant_id: str, minimum: int) -> None:
    """Run the outbox relay until the tenant feed holds at least ``minimum`` entries."""
    settings = settings_for_test()

    async def run() -> None:
        engine = create_engine(settings)
        redis = create_redis(settings)
        try:
            for _ in range(40):
                await publish_pending(create_session_factory(engine), redis)
                if await redis.xlen(feed_stream(tenant_id)) >= minimum:
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("events did not reach the tenant feed")
        finally:
            await redis.aclose()
            await engine.dispose()

    asyncio.run(run())


def read_feed(
    s: Setup, *, params: dict[str, str] | None = None, last_event_id: str = "0-0"
) -> list[dict[str, Any]]:
    """Read the stream until the server closes it (control_stream_max_s=2)."""
    events: list[dict[str, Any]] = []
    with s.client.stream(
        "GET",
        "/v1/events/stream",
        params=params or {},
        headers={**s.auditor, "Last-Event-ID": last_event_id},
    ) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


# ------------------------------------------------------------------ overview metrics (13.2.2)


def test_overview_is_zero_for_a_new_tenant(setup: Setup) -> None:
    response = setup.client.get("/v1/metrics/overview", headers=setup.auditor)
    assert response.status_code == 200
    assert_matches("MetricsOverview", response)
    body = response.json()
    assert body["active_agents"] == 0
    assert body["actions_today"] == 0
    assert body["success_rate"] is None
    assert body["cost_today_usd"] is None
    assert body["category_counts_today"] == {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "PROHIBITED": 0}


def test_overview_counts_agents_actions_and_categories(setup: Setup) -> None:
    _, token = register(setup)
    proposed = propose_read(setup, token)
    response = setup.client.get(
        "/v1/metrics/overview", params={"tz": "Asia/Kolkata"}, headers=setup.admin
    )
    assert response.status_code == 200
    assert_matches("MetricsOverview", response)
    body = response.json()
    assert body["active_agents"] == 1
    assert body["actions_today"] == 1
    category = proposed["decision"]["category"]
    assert body["category_counts_today"][category] == 1
    assert sum(body["category_counts_today"].values()) == 1


def test_overview_rejects_an_unknown_time_zone(setup: Setup) -> None:
    response = setup.client.get(
        "/v1/metrics/overview", params={"tz": "Mars/Olympus"}, headers=setup.admin
    )
    assert_problem(response, 422, "VALIDATION_ERROR")


def test_overview_needs_an_admin_token(setup: Setup) -> None:
    assert setup.client.get("/v1/metrics/overview").status_code == 401
    _, agent_token = register(setup)
    assert setup.client.get("/v1/metrics/overview", headers=agent_token).status_code == 401


# ------------------------------------------------------------------ tenant feed (13.1.6)


def test_feed_streams_tenant_events_with_type_and_agent_filters(setup: Setup) -> None:
    first, token = register(setup)
    second, _ = register(setup)
    propose_read(setup, token)
    relay(setup.world.tenant_id, minimum=4)  # 2 x agent.registered + action.proposed/decided

    everything = read_feed(setup)
    types = [e["type"] for e in everything]
    assert types.count("agent.registered") == 2
    assert "action.proposed" in types
    assert "action.decided" in types
    assert all(e["tenant_id"] == setup.world.tenant_id for e in everything)
    ids = [e["id"] for e in everything]
    assert ids == sorted(ids, key=lambda i: tuple(int(p) for p in i.split("-")))

    agents_only = read_feed(setup, params={"types": "agent.*"})
    assert {e["type"] for e in agents_only} == {"agent.registered"}

    exact = read_feed(setup, params={"types": "action.decided"})
    assert [e["type"] for e in exact] == ["action.decided"]

    for_second = read_feed(setup, params={"agent_id": second})
    assert [e["data"]["agent_id"] for e in for_second] == [second]
    assert all(e["data"]["agent_id"] == first for e in read_feed(setup, params={"agent_id": first}))


def test_feed_never_carries_action_parameters(setup: Setup) -> None:
    _, token = register(setup)
    propose_read(setup, token)
    relay(setup.world.tenant_id, minimum=3)
    events = read_feed(setup, params={"types": "action.*"})
    assert events
    for event in events:  # 09 §5: IDs, types, resource strings and outcomes only
        assert not {"parameters", "canonical_action", "context", "reasoning"} & set(event["data"])


def test_feed_resumes_after_last_event_id(setup: Setup) -> None:
    register(setup)
    relay(setup.world.tenant_id, minimum=1)
    first = read_feed(setup)
    register(setup)
    relay(setup.world.tenant_id, minimum=2)
    rest = read_feed(setup, last_event_id=first[-1]["id"])
    assert [e["id"] for e in rest if e["id"] == first[-1]["id"]] == []
    assert [e["type"] for e in rest] == ["agent.registered"]


def test_feed_asks_for_a_resync_when_the_resume_point_was_trimmed(setup: Setup) -> None:
    register(setup)
    register(setup)
    relay(setup.world.tenant_id, minimum=2)
    settings = settings_for_test()

    async def trim() -> None:
        redis = create_redis(settings)
        try:
            await redis.xtrim(feed_stream(setup.world.tenant_id), maxlen=1, approximate=False)
        finally:
            await redis.aclose()

    asyncio.run(trim())
    events = read_feed(setup, last_event_id="1-0")
    assert events[0]["type"] == "resync.required"
    assert events[0]["data"] == {"reason": "last_event_id_too_old"}
    assert len(events) == 1  # continues live from the newest entry


def test_feed_rejects_bad_filters_and_missing_tokens(setup: Setup) -> None:
    response = setup.client.get(
        "/v1/events/stream", params={"types": "action.*;drop"}, headers=setup.admin
    )
    assert_problem(response, 422, "VALIDATION_ERROR")
    response = setup.client.get(
        "/v1/events/stream", params={"types": ",".join(["a.b"] * 21)}, headers=setup.admin
    )
    assert_problem(response, 422, "VALIDATION_ERROR")
    response = setup.client.get(
        "/v1/events/stream", params={"agent_id": "not-an-id"}, headers=setup.admin
    )
    assert response.status_code == 422
    assert setup.client.get("/v1/events/stream").status_code == 401


@pytest.mark.parametrize("path", ["/v1/events/stream", "/v1/agents/me/control-stream"])
def test_idle_streams_send_keep_alives_instead_of_timing_out(path: str) -> None:
    """XREAD BLOCK longer than the Redis socket timeout used to raise on an idle stream."""
    world = make_world()
    settings = settings_for_test(
        redis_timeout_ms=200, control_stream_block_ms=500, control_stream_max_s=2
    )
    with api_client(settings) as client:
        s = Setup(client, world, bearer(login(client, world.users["superadmin"])["access_token"]),
                  bearer(login(client, world.users["auditor"])["access_token"]))  # fmt: skip
        # The feed case registers nothing, so no event can arrive while the stream is idle.
        headers = s.auditor if path == "/v1/events/stream" else register(s)[1]
        with client.stream("GET", path, headers=headers) as response:
            assert response.status_code == 200
            lines = list(response.iter_lines())
    keep_alives = [line for line in lines if line.startswith(":")]
    assert 2 <= len(keep_alives) <= 5  # about one per 500 ms over 2 s, none per poll
    assert not [line for line in lines if line.startswith("data: ")]
