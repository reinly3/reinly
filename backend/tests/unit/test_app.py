from __future__ import annotations

from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import text

from reinly_server.core.config import load_settings
from reinly_server.core.container import Container
from reinly_server.core.deps import SessionDep
from reinly_server.main import create_app

from .fakes import FakeRedis


def test_docs_only_in_local_environments() -> None:
    local = create_app(
        container=Container(settings=load_settings(env="test")), configure_logs=False
    )
    assert TestClient(local).get("/openapi.json").status_code == 200

    prod_settings = load_settings(
        env="production",
        secret_key="k" * 48,
        database_url="postgresql://u:real-password@db:5432/reinly",
        tls_terminated_by_proxy=True,  # 18.6: production states how TLS is provided
        internal_tls="not_required",
    )
    prod = create_app(container=Container(settings=prod_settings), configure_logs=False)
    assert TestClient(prod).get("/openapi.json").status_code == 404
    assert TestClient(prod).get("/docs").status_code == 404


def test_session_dependency_fails_closed_without_database() -> None:
    # Fake Redis so the request passes the rate limiter and reaches the session dependency.
    container = Container(settings=load_settings(env="test"), redis=FakeRedis())  # type: ignore[arg-type]
    app = create_app(container=container, configure_logs=False)
    router = APIRouter()

    @router.get("/test/db")
    async def use_db(session: SessionDep) -> dict[str, int]:
        value = await session.scalar(text("SELECT 1"))
        return {"value": int(value or 0)}

    app.include_router(router)
    response = TestClient(app).get("/test/db")
    assert response.status_code == 503
    assert response.json()["code"] == "GOVERNANCE_UNAVAILABLE"


def test_app_without_container_answers_503() -> None:
    app = create_app(load_settings(env="test"), configure_logs=False)
    # No lifespan has run (TestClient used without "with"), so there is no container yet.
    response = TestClient(app).get("/readyz")
    assert response.status_code == 503
    assert response.json()["code"] == "GOVERNANCE_UNAVAILABLE"
