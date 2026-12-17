from __future__ import annotations

from fastapi.testclient import TestClient

from reinly_server.core.config import load_settings
from reinly_server.main import create_app


def test_readiness_with_real_database_and_redis() -> None:
    app = create_app(load_settings(env="test"), configure_logs=False)
    with TestClient(app) as client:  # runs the lifespan: real engine and Redis client
        response = client.get("/readyz")
    assert response.status_code == 200, response.text
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_readiness_fails_when_database_is_unreachable() -> None:
    settings = load_settings(
        env="test", database_url="postgresql://reinly:x@127.0.0.1:1/reinly", readiness_timeout_s=2.0
    )
    with TestClient(create_app(settings, configure_logs=False)) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "failed"
