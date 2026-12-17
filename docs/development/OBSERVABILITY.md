# Observability of the platform itself (task 3.2.5)

How to tell whether Reinly is healthy. (Governance data such as actions, decisions and approvals is a product feature with its own dashboard; this page is about operating the service.)

| Signal | What | Where |
|---|---|---|
| **Health** | `/healthz` (process alive), `/readyz` (DB + Redis reachable within 1 s, otherwise 503) | Load balancer, Docker `HEALTHCHECK`, deploy script |
| **Metrics** | Prometheus at `/metrics` | Scraped from the internal network; blocked at the public proxy; optional `REINLY_METRICS_TOKEN` |
| **Traces** | OpenTelemetry, OTLP/HTTP | Off unless `REINLY_OTEL_EXPORTER_OTLP_ENDPOINT` is set; local Jaeger via `make stack-observability` |
| **Logs** | JSON lines on stdout with `request_id`, and `trace_id`/`span_id` when tracing is on; secrets redacted | Container logs → your log platform |
| **Errors** | Every 5xx: counted (`reinly_http_server_errors_total{route}`), logged with stack trace and request ID, recorded on the trace span | Alert on the counter; find details by request ID |

## Metrics

| Metric | Type | Labels |
|---|---|---|
| `reinly_http_requests_total` | counter | method, route (template, e.g. `/v1/agents/{agent_id}`), status |
| `reinly_http_request_duration_seconds` | histogram | method, route |
| `reinly_http_server_errors_total` | counter | route |
| `reinly_rate_limited_total` | counter | — |
| `reinly_rate_limit_backend_errors_total` | counter | — |
| `reinly_build_info` | info | version, service, env |

Labels never contain IDs or raw paths (bounded cardinality). Later phases add decision latency (NFR-01), decisions by outcome and category, approvals pending, kill-switch state, and outbox backlog.

### Suggested alerts (once staging exists)

- `/readyz` failing for > 1 minute.
- `rate(reinly_http_server_errors_total[5m]) > 0` sustained for 5 minutes.
- p95 of `reinly_http_request_duration_seconds` above 50 ms on governance routes (NFR-01) for 10 minutes.
- `reinly_rate_limit_backend_errors_total` increasing (Redis trouble means requests are being denied).

## Tracing

- Each request gets a server span. Incoming W3C `traceparent` headers continue the caller's trace, so the SDK can link agent → Reinly.
- `/healthz`, `/readyz` and `/metrics` are not traced.
- Sampling: `REINLY_OTEL_SAMPLE_RATIO` (default 1.0; the caller's sampling decision is respected).
- Database and Redis client spans can be added with the OpenTelemetry SQLAlchemy and Redis instrumentations when needed (Phase 18 performance work).

## Error tracking

Errors are tracked with the signals above rather than a separate SaaS: the 5xx counter alerts you, the request ID in the response finds the log line with the stack trace, and the trace shows where it happened. A hosted error tracker (e.g. Sentry) can be added later; it would plug into the same error handler in `core/middleware.py`.
