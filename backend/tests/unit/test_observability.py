from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from reinly_server.core.config import load_settings
from reinly_server.core.container import Container
from reinly_server.core.log_config import JsonFormatter
from reinly_server.main import create_app

from .fakes import FakeRedis, ok_check


def _client(**overrides: object) -> TestClient:
    settings = load_settings(env="test", **overrides)
    container = Container(
        settings=settings, redis=FakeRedis(), readiness_checks={"database": ok_check}
    )  # type: ignore[arg-type]
    app = create_app(container=container, configure_logs=False)

    @app.get("/test/items/{item_id}")
    async def item(item_id: str) -> dict[str, str]:
        return {"id": item_id}

    @app.get("/test/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    return TestClient(app)


def test_metrics_use_route_templates_not_raw_paths() -> None:
    client = _client()
    client.get("/test/items/act_1")
    client.get("/test/items/act_2")
    text = client.get("/metrics").text
    assert (
        'reinly_http_requests_total{method="GET",route="/test/items/{item_id}",status="200"} 2.0'
        in text
    )
    assert "act_1" not in text
    assert "reinly_http_request_duration_seconds_bucket" in text
    assert 'reinly_build_info{env="test"' in text


def test_server_errors_are_counted() -> None:
    client = _client()
    assert client.get("/test/boom").status_code == 500
    assert 'reinly_http_server_errors_total{route="/test/boom"} 1.0' in client.get("/metrics").text


def test_rate_limited_requests_are_counted() -> None:
    client = _client(rate_limit_per_minute=1)
    client.get("/test/items/a")
    client.get("/test/items/a")
    assert "reinly_rate_limited_total 1.0" in client.get("/metrics").text


def test_metrics_token_is_required_when_configured() -> None:
    client = _client(metrics_token="metrics-test-value-1234")  # noqa: S106 - test value
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer metrics-test-value-1234"})
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("text/plain")


def test_metrics_can_be_disabled() -> None:
    assert _client(metrics_enabled=False).get("/metrics").status_code == 404


def test_tracing_is_off_by_default() -> None:
    client = _client()
    assert getattr(client.app.state, "tracer_provider", None) is None  # type: ignore[attr-defined]


def test_tracing_records_server_spans_and_continues_traces() -> None:
    exporter = InMemorySpanExporter()
    settings = load_settings(env="test")
    container = Container(
        settings=settings, redis=FakeRedis(), readiness_checks={"database": ok_check}
    )  # type: ignore[arg-type]
    app = create_app(container=container, configure_logs=False, span_exporter=exporter)

    @app.get("/test/traced")
    async def traced() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    client.get("/test/traced", headers={"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"})
    client.get("/healthz")  # excluded
    spans = exporter.get_finished_spans()
    server = [s for s in spans if s.kind.name == "SERVER"]
    assert len(server) == 1
    assert format(server[0].context.trace_id, "032x") == trace_id
    assert all("/healthz" not in (s.name or "") for s in spans)


def test_logs_carry_trace_ids_inside_a_span() -> None:
    tracer = TracerProvider().get_tracer("test")
    record = logging.getLogger("reinly.test").makeRecord(
        "reinly.test", logging.INFO, __file__, 1, "hi", (), None
    )
    formatter = JsonFormatter(service="s", env="test")
    assert "trace_id" not in json.loads(formatter.format(record))
    with tracer.start_as_current_span("work") as span:
        data = json.loads(formatter.format(record))
        assert data["trace_id"] == format(span.get_span_context().trace_id, "032x")
        assert data["span_id"] == format(span.get_span_context().span_id, "016x")
