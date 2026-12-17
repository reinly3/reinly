from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import FastAPI
from fastapi.testclient import TestClient

from reinly_server import __version__

from .fakes import ok_check


async def failing_check() -> None:
    raise ConnectionError("db down: password=hunter2")


async def slow_check() -> None:
    await asyncio.sleep(5)


def test_liveness(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {}, "version": __version__}


def test_ready_when_all_checks_pass(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_not_ready_when_a_check_fails(app_factory: Callable[..., FastAPI]) -> None:
    client = TestClient(app_factory({"database": failing_check, "redis": ok_check}))
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "failed", "redis": "ok"},
        "version": __version__,
    }
    assert "hunter2" not in response.text


def test_slow_check_times_out(app_factory: Callable[..., FastAPI]) -> None:
    app = app_factory({"database": slow_check})
    app.state.container.settings = app.state.container.settings.model_copy(
        update={"readiness_timeout_s": 0.05}
    )
    response = TestClient(app).get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "failed"}


def test_not_ready_without_any_checks(app_factory: Callable[..., FastAPI]) -> None:
    response = TestClient(app_factory({})).get("/readyz")
    assert response.status_code == 503
