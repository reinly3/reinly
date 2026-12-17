from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from reinly_server.core.ids import is_valid_id


def test_request_id_is_generated(client: TestClient) -> None:
    response = client.get("/healthz")
    assert is_valid_id(response.headers["x-request-id"], "req")


def test_safe_incoming_request_id_is_kept(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "sdk-7c1e1b0e:attempt-1"})
    assert response.headers["x-request-id"] == "sdk-7c1e1b0e:attempt-1"


@pytest.mark.parametrize("bad", ["short", "has space in it", "x" * 129, "line\nbreak-injection"])
def test_unsafe_incoming_request_id_is_replaced(client: TestClient, bad: str) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": bad.replace("\n", "%0A")})
    assert response.headers["x-request-id"] != bad
    assert is_valid_id(response.headers["x-request-id"], "req")


def test_each_request_gets_its_own_id(client: TestClient) -> None:
    ids = {client.get("/healthz").headers["x-request-id"] for _ in range(5)}
    assert len(ids) == 5


def test_access_log_line(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="reinly.access")
    response = client.get("/healthz?token=should-not-be-logged")
    records = [r for r in caplog.records if r.name == "reinly.access"]
    assert len(records) == 1
    record = records[0]
    assert record.__dict__["http_status"] == 200
    assert record.__dict__["http_path"] == "/healthz"
    assert record.__dict__["http_method"] == "GET"
    assert "should-not-be-logged" not in str(record.__dict__)
    assert response.status_code == 200
