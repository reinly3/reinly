"""Contract tests (task 3.2.8): the running app must match the reviewed API design.

docs/architecture/api/openapi.yaml is the contract. These tests check that every route the
app serves exists there with the same method and operationId, and that real responses
validate against the contract's schemas. Routes may be added to the app only together
with the design document.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from jsonschema import Draft202012Validator

from reinly_server.core.config import load_settings
from reinly_server.core.container import Container
from reinly_server.main import create_app

from ..unit.fakes import FakeRedis, ok_check

HTTP_METHODS = {"get", "put", "post", "delete", "patch"}


async def failing_check() -> None:
    raise ConnectionError("down")


def _app(**settings: Any) -> FastAPI:
    container = Container(
        settings=load_settings(env="test", **settings),
        redis=FakeRedis(),  # type: ignore[arg-type]
        readiness_checks={"database": ok_check, "redis": ok_check},
    )
    return create_app(container=container, configure_logs=False)


def _validate(spec: dict[str, Any], schema_name: str, response: Response) -> None:
    validator = Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema_name}", "components": spec["components"]}
    )
    errors = [e.message for e in validator.iter_errors(response.json())]
    assert not errors, f"{response.request.url.path} does not match {schema_name}: {errors}"


def test_every_implemented_route_is_in_the_design(design_spec: dict[str, Any]) -> None:
    implemented = _app().openapi()["paths"]
    for path, item in implemented.items():
        assert path in design_spec["paths"], (
            f"{path} is served but not in docs/architecture/api/openapi.yaml"
        )
        for method, operation in item.items():
            if method not in HTTP_METHODS:
                continue
            design_op = design_spec["paths"][path].get(method)
            assert design_op is not None, f"{method.upper()} {path} is not in the design"
            assert operation["operationId"] == design_op["operationId"], f"{method.upper()} {path}"


def test_liveness_matches_health_schema(design_spec: dict[str, Any]) -> None:
    _validate(design_spec, "Health", TestClient(_app()).get("/healthz"))


@pytest.mark.parametrize("ready", [True, False])
def test_readiness_matches_health_schema(design_spec: dict[str, Any], ready: bool) -> None:
    app = _app()
    if not ready:
        app.state.container.readiness_checks = {"database": failing_check}
    response = TestClient(app).get("/readyz")
    assert response.status_code == (200 if ready else 503)
    _validate(design_spec, "Health", response)


def test_not_found_matches_problem_schema(design_spec: dict[str, Any]) -> None:
    response = TestClient(_app()).get("/v1/does-not-exist")
    assert response.status_code == 404
    _validate(design_spec, "Problem", response)


def test_rate_limited_matches_problem_schema(
    design_spec: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both requests must land in the same one-minute window; with the real clock the test
    # failed when they straddled a minute boundary (seen once on main CI, py3.12).
    from reinly_server.core import rate_limit

    monkeypatch.setattr(rate_limit.time, "time", lambda: 1_800_000_030.0)
    client = TestClient(_app(rate_limit_per_minute=1))
    client.get("/v1/x")
    response = client.get("/v1/x")
    assert response.status_code == 429
    _validate(design_spec, "Problem", response)


def test_unauthorized_metrics_matches_problem_schema(design_spec: dict[str, Any]) -> None:
    response = TestClient(_app(metrics_token="contract-test-value-0001")).get("/metrics")  # noqa: S106
    assert response.status_code == 401
    _validate(design_spec, "Problem", response)
