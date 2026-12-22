"""Prometheus metrics for the platform itself (task 3.2.5).

Each app gets its own ``CollectorRegistry`` (no global state), exposed at ``/metrics``.
Labels use the **route template** (``/v1/agents/{agent_id}``), never the raw path, so
IDs don't explode label cardinality.

``/metrics`` belongs on the internal network (Prometheus scrapes it). If
``REINLY_METRICS_TOKEN`` is set, the endpoint also requires ``Authorization: Bearer``.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    Info,
    generate_latest,
)

from reinly_server import __version__
from reinly_server.core.errors import ErrorCode, ReinlyError

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


class Metrics:
    def __init__(self, service: str, env: str) -> None:
        self.registry = CollectorRegistry(auto_describe=True)
        self.requests = Counter(
            "reinly_http_requests",
            "HTTP requests by route template and status code.",
            ["method", "route", "status"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "reinly_http_request_duration_seconds",
            "HTTP request duration by route template.",
            ["method", "route"],
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self.server_errors = Counter(
            "reinly_http_server_errors",
            "Responses with status >= 500 (details are in the logs, by request ID).",
            ["route"],
            registry=self.registry,
        )
        self.rate_limited = Counter(
            "reinly_rate_limited",
            "Requests refused with 429 by the rate limiter.",
            registry=self.registry,
        )
        self.rate_limit_errors = Counter(
            "reinly_rate_limit_backend_errors",
            "Rate limiter could not reach Redis.",
            registry=self.registry,
        )
        self.auth_failures = Counter(
            "reinly_auth_failures",
            "Refused authentication attempts by kind (agent, admin) and reason.",
            ["kind", "reason"],
            registry=self.registry,
        )
        # Governance (18.18). Decisions are counted by the process that made them; the
        # gauges below are a snapshot of shared state, refreshed by every replica (alert on
        # max(), not sum()).
        self.decisions = Counter(
            "reinly_decisions",
            "Proposals decided, by outcome, final category and resulting action status.",
            ["outcome", "category", "status"],
            registry=self.registry,
        )
        self.pending_approvals = Gauge(
            "reinly_pending_approvals", "Approvals waiting for a human.", registry=self.registry
        )
        self.oldest_pending_approval = Gauge(
            "reinly_oldest_pending_approval_seconds",
            "Age of the oldest approval still waiting (0 when none).",
            registry=self.registry,
        )
        self.audit_unsealed = Gauge(
            "reinly_audit_unsealed_entries",
            "Audit entries not yet sealed into the hash chain (sealer lag).",
            registry=self.registry,
        )
        self.outbox_backlog = Gauge(
            "reinly_outbox_backlog",
            "Live events not yet published to Redis (relay lag).",
            registry=self.registry,
        )
        self.global_stops = Gauge(
            "reinly_global_stops_engaged",
            "Tenants whose global kill switch is engaged.",
            registry=self.registry,
        )
        self.snapshot_time = Gauge(
            "reinly_metrics_snapshot_timestamp_seconds",
            "When the governance gauges were last refreshed (Unix time).",
            registry=self.registry,
        )
        info = Info("reinly_build", "Build information.", registry=self.registry)
        info.info({"version": __version__, "service": service, "env": env})

    def observe(self, method: str, route: str, status: int, duration_s: float) -> None:
        self.requests.labels(method, route, str(status)).inc()
        self.latency.labels(method, route).observe(duration_s)
        if status >= 500:
            self.server_errors.labels(route).inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)


router = APIRouter(tags=["health"])


@router.get("/metrics", operation_id="metrics", include_in_schema=True, response_class=Response)
async def metrics_endpoint(request: Request) -> Response:
    container = getattr(request.app.state, "container", None)
    metrics: Metrics | None = getattr(request.app.state, "metrics", None)
    settings = getattr(container, "settings", None)
    if metrics is None or settings is None or not settings.metrics_enabled:
        raise ReinlyError(code=ErrorCode.NOT_FOUND)
    if settings.metrics_token is not None:
        expected = "Bearer " + settings.metrics_token.get_secret_value()
        supplied = request.headers.get("authorization", "")
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise ReinlyError(code=ErrorCode.AUTH_INVALID_CREDENTIALS)
    return Response(metrics.render(), media_type=CONTENT_TYPE_LATEST)
