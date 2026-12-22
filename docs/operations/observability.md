# Platform observability: metrics, dashboard and alerts (task 18.18)

## Metrics

The API exposes Prometheus metrics at `/metrics`. Keep it on the internal network, or set `REINLY_METRICS_TOKEN`.

| Metric | Type | What it tells you |
|---|---|---|
| `reinly_http_requests_total{method, route, status}` | counter | Traffic and status codes per route template |
| `reinly_http_request_duration_seconds{method, route}` | histogram | Latency; `POST /v1/actions` is the decision path |
| `reinly_http_server_errors_total{route}` | counter | 5xx responses |
| `reinly_rate_limited_total`, `reinly_rate_limit_backend_errors_total` | counter | 429s from the per-client limit, and Redis failures behind them |
| `reinly_auth_failures_total{kind, reason}` | counter | Refused agent and admin authentication |
| `reinly_decisions_total{outcome, category, status}` | counter | **New.** Every proposal answered, by decision outcome, final category and the action's resulting status |
| `reinly_pending_approvals` | gauge | **New.** Approvals waiting for a human |
| `reinly_oldest_pending_approval_seconds` | gauge | **New.** How long the oldest one has waited |
| `reinly_audit_unsealed_entries` | gauge | **New.** Audit sealer lag |
| `reinly_outbox_backlog` | gauge | **New.** Live events not yet published (dashboard feed and agent control stream lag) |
| `reinly_global_stops_engaged` | gauge | **New.** Tenants whose global kill switch is on |
| `reinly_metrics_snapshot_timestamp_seconds` | gauge | **New.** When the gauges above were refreshed |

**How the gauges work.** A background loop refreshes them every 15 seconds with a handful of indexed counts. Every API replica refreshes them and reports the same values, so dashboards and alerts use `max()`, not `sum()`. Counters belong to the process that handled the request, so use `sum(rate(...))` for those.

## Dashboard

Import `infra/observability/grafana/reinly-platform.json` into Grafana and pick your Prometheus data source. It shows:

- **Top row:** global stops engaged (red when any), pending approvals and the oldest wait, proposals per second, unsealed audit entries, outbox backlog.
- **Panels below:** proposals by resulting status, decisions by category, proposal latency p50/p95/p99, refusals (503, 429, 5xx), authentication failures, requests by route, and the pipelines.

## Alerts

`infra/observability/alerts.yml` holds 12 rules in four groups. Local Prometheus loads it (`make stack-observability`), and the Helm chart ships the same file as a PrometheusRule.

| Alert | Severity | Fires when | First step |
|---|---|---|---|
| ReinlyAPIDown | critical | An instance can't be scraped for 2 min | Check the pod or container and `/readyz` |
| ReinlyGovernanceRefusing | critical | Proposals answered 503 for 5 min | A dependency is down: PostgreSQL, Redis or the evaluator. Agents are blocked, not ungoverned |
| ReinlyRateLimiterBackendErrors | critical | The rate limiter can't reach Redis | Restore Redis; requests are refused meanwhile |
| ReinlyGlobalStopEngaged | critical | Any tenant's global stop is on | Confirm it is intended; release it after the incident |
| ReinlyHighErrorRate | warning | Over 2 % 5xx for 10 min | Find request IDs in error logs |
| ReinlyDecisionLatencyHigh | warning | p95 proposal latency over 250 ms for 10 min | CPU, database load; see the latency panel |
| ReinlyApprovalsWaiting | warning | An approval has waited over 30 min | Approvers' notifications (dashboard, webhook, Slack) |
| ReinlyBlockedSpike | warning | Over half of proposals blocked for 15 min | A misbehaving agent, or a policy change; see analytics |
| ReinlyAuthFailuresSpike | warning | Over 1 failed authentication per second for 10 min | Check the `reason` label; revoked key still in use, or credential stuffing |
| ReinlyAuditSealerLagging | warning | Over 10,000 unsealed audit entries for 15 min | Sealer errors in logs; database load |
| ReinlyOutboxBacklog | warning | Over 1,000 unpublished events for 10 min | Redis reachability; relay errors in logs |
| ReinlyMetricsSnapshotStale | warning | The gauges haven't been refreshed for 5 min | `metrics-snapshot` errors in logs; until it's fixed, the gauge alerts are blind |

Thresholds are starting points. Tune them after a few weeks of real traffic.

## Tests

- `backend/tests/unit/test_observability.py`:
  - every metric used by an alert or a dashboard panel is one the API exports;
  - every alert has a severity and a summary;
  - the chart's copy of the alerts is identical;
  - the dashboard JSON is valid.
- `backend/tests/integration/test_governance_metrics.py`: after real proposals, an approval and a global stop, `/metrics` shows the decision counter and every gauge.

**Not tested here:** `promtool check rules` and a real Grafana import, because those tools aren't installed in this environment. Run `promtool check rules infra/observability/alerts.yml` once Prometheus is installed.
