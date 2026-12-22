from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reinly_server.core import rate_limit
from reinly_server.core.config import load_settings
from reinly_server.core.container import Container
from reinly_server.core.rate_limit import RateLimiter, client_key
from reinly_server.main import create_app

from .fakes import FakeRedis, ok_check


def _app(
    limit: int = 3, *, redis: FakeRedis | None = None, on_error: str = "deny", env: str = "test"
) -> FastAPI:
    settings = load_settings(
        env=env, rate_limit_per_minute=limit, rate_limit_on_redis_error=on_error
    )
    container = Container(
        settings=settings,
        redis=redis if redis is not None else FakeRedis(),  # type: ignore[arg-type]
        readiness_checks={"database": ok_check},
    )
    app = create_app(container=container, configure_logs=False)

    @app.get("/test/ping")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    return app


def test_requests_under_the_limit_pass() -> None:
    client = TestClient(_app(limit=3))
    assert [client.get("/test/ping").status_code for _ in range(3)] == [200, 200, 200]


def test_over_the_limit_is_429_with_retry_after() -> None:
    client = TestClient(_app(limit=2))
    client.get("/test/ping")
    client.get("/test/ping")
    response = client.get("/test/ping")
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "RATE_LIMITED"
    assert body["retryable"] is True
    assert body["request_id"] == response.headers["x-request-id"]
    assert 1 <= int(response.headers["retry-after"]) <= 60
    assert response.headers["ratelimit-limit"] == "2"


def test_each_credential_has_its_own_budget() -> None:
    client = TestClient(_app(limit=1))
    assert client.get("/test/ping", headers={"Authorization": "Bearer one"}).status_code == 200
    assert client.get("/test/ping", headers={"Authorization": "Bearer two"}).status_code == 200
    assert client.get("/test/ping", headers={"Authorization": "Bearer one"}).status_code == 429


def test_health_endpoints_are_not_limited() -> None:
    client = TestClient(_app(limit=1))
    assert all(client.get("/healthz").status_code == 200 for _ in range(5))
    assert all(client.get("/readyz").status_code == 200 for _ in range(5))


def test_redis_failure_fails_closed() -> None:
    redis = FakeRedis()
    redis.fail = True
    response = TestClient(_app(redis=redis)).get("/test/ping")
    assert response.status_code == 503
    assert response.json()["code"] == "GOVERNANCE_UNAVAILABLE"


def test_redis_failure_can_be_allowed_in_local_development() -> None:
    redis = FakeRedis()
    redis.fail = True
    response = TestClient(_app(redis=redis, on_error="allow", env="local")).get("/test/ping")
    assert response.status_code == 200


def test_allow_on_error_is_refused_outside_local() -> None:
    with pytest.raises(ValueError, match="RATE_LIMIT_ON_REDIS_ERROR"):
        load_settings(
            env="production",
            secret_key="k" * 48,
            database_url="postgresql://u:real-password@db:5432/reinly",
            rate_limit_on_redis_error="allow",
        )


def test_missing_redis_fails_closed() -> None:
    container = Container(settings=load_settings(env="test"))
    app = create_app(container=container, configure_logs=False)
    assert TestClient(app).get("/anything").status_code == 503


def test_disabled_limiter_lets_requests_through() -> None:
    container = Container(settings=load_settings(env="test", rate_limit_enabled=False))
    app = create_app(container=container, configure_logs=False)
    assert TestClient(app).get("/anything").status_code == 404


async def test_window_counts_and_resets() -> None:
    redis = FakeRedis()
    limiter = RateLimiter(redis, limit=2, window_s=60)  # type: ignore[arg-type]
    t0 = 1_800_000_000.0  # start of a window (divisible by 60)
    assert (await limiter.hit("c", now=t0)).allowed
    assert (await limiter.hit("c", now=t0 + 1)).allowed
    over = await limiter.hit("c", now=t0 + 2)
    assert not over.allowed
    assert over.retry_after_s == 58
    assert (await limiter.hit("c", now=t0 + 60)).allowed  # next window
    assert set(redis.expiries.values()) == {120}


def test_client_key_uses_auth_hash_not_the_secret() -> None:
    key = client_key(
        {"headers": [(b"authorization", b"Bearer super-secret-token")], "client": ("1.2.3.4", 1)}
    )
    assert key.startswith("auth:")
    assert "super-secret-token" not in key
    assert client_key({"headers": [], "client": ("1.2.3.4", 1)}) == "ip:1.2.3.4"


def test_limit_applies_across_app_instances_sharing_redis(
    app_factory: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both requests must land in the same one-minute window; with the wall clock they
    # sometimes straddled a minute boundary and the second one was allowed (flaky in CI).
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 1_800_000_030.0))
    shared = FakeRedis()
    first, second = TestClient(_app(limit=1, redis=shared)), TestClient(_app(limit=1, redis=shared))
    assert first.get("/test/ping").status_code == 200
    assert second.get("/test/ping").status_code == 429
