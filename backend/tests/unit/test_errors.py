from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reinly_server.core.errors import (
    ERROR_SPECS,
    ErrorCode,
    NotFoundError,
    ReinlyError,
    ValidationFailedError,
)

OPENAPI = Path(__file__).resolve().parents[3] / "docs" / "architecture" / "api" / "openapi.yaml"


@pytest.fixture
def client(app_factory: Callable[..., FastAPI]) -> TestClient:
    app = app_factory()

    @app.get("/test/not-found")
    async def not_found() -> None:
        raise NotFoundError("agent agt_x not found")

    @app.get("/test/invalid")
    async def invalid() -> None:
        raise ValidationFailedError(errors=[{"pointer": "/name", "message": "too long"}])

    @app.get("/test/stopped")
    async def stopped() -> None:
        raise ReinlyError(
            code=ErrorCode.AGENT_SUSPENDED, action_id="act_01JFAKEACT0000000000000000"
        )

    @app.get("/test/crash")
    async def crash() -> None:
        raise RuntimeError("internal detail: password=hunter2")

    @app.get("/test/typed")
    async def typed(limit: int) -> dict[str, int]:
        return {"limit": limit}

    return TestClient(app)


def _assert_problem(response: object, status: int, code: str) -> dict[str, object]:
    from httpx import Response

    assert isinstance(response, Response)
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    body: dict[str, object] = response.json()
    assert body["code"] == code
    assert body["status"] == status
    assert body["type"] == "https://reinly.dev/errors/" + code.lower().replace("_", "-")
    assert body["request_id"] == response.headers["x-request-id"]
    assert isinstance(body["retryable"], bool)
    return body


def test_reinly_error(client: TestClient) -> None:
    body = _assert_problem(client.get("/test/not-found"), 404, "NOT_FOUND")
    assert body["detail"] == "agent agt_x not found"
    assert body["instance"] == "/test/not-found"


def test_error_with_field_errors(client: TestClient) -> None:
    body = _assert_problem(client.get("/test/invalid"), 422, "VALIDATION_ERROR")
    assert body["errors"] == [{"pointer": "/name", "message": "too long"}]


def test_error_with_action_id(client: TestClient) -> None:
    body = _assert_problem(client.get("/test/stopped"), 403, "AGENT_SUSPENDED")
    assert body["action_id"] == "act_01JFAKEACT0000000000000000"


def test_unexpected_exception_is_500_without_detail(client: TestClient) -> None:
    response = client.get("/test/crash")
    body = _assert_problem(response, 500, "INTERNAL_ERROR")
    assert "detail" not in body
    assert "hunter2" not in response.text


def test_request_validation_error_has_pointers(client: TestClient) -> None:
    body = _assert_problem(
        client.get("/test/typed", params={"limit": "many"}), 422, "VALIDATION_ERROR"
    )
    errors = body["errors"]
    assert isinstance(errors, list)
    assert errors[0]["pointer"] == "/query/limit"


def test_unknown_route(client: TestClient) -> None:
    _assert_problem(client.get("/nope"), 404, "NOT_FOUND")


def test_wrong_method(client: TestClient) -> None:
    _assert_problem(client.post("/healthz"), 405, "METHOD_NOT_ALLOWED")


def test_every_code_has_a_spec() -> None:
    assert set(ERROR_SPECS) == set(ErrorCode)


def test_codes_match_the_openapi_contract() -> None:
    api = yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))
    contract = set(api["components"]["schemas"]["Problem"]["properties"]["code"]["enum"])
    assert {c.value for c in ErrorCode} == contract


def test_statuses_match_the_error_catalogue() -> None:
    catalogue = (OPENAPI.parents[1] / "11-errors-and-exceptions.md").read_text(encoding="utf-8")
    for code, (status, _title, _retryable) in ERROR_SPECS.items():
        assert f"| `{code.value}` | {status} |" in catalogue, code
