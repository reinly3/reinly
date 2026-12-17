# 1.1.5 — Non-Functional Requirements

Status: DRAFT. Target numbers are proposals; confirm them before Phase 2.

Targets apply to the reference deployment: one API instance, PostgreSQL and Redis on the same host or LAN, 4 vCPU / 8 GB RAM, unless stated otherwise. "MVP target" applies at M4; "v1 target" at M6.

## Performance and latency

Every governed action waits for a decision, so latency is a product feature.

| ID | Requirement | MVP target | v1 target | Verified by |
|---|---|---|---|---|
| NFR-01 | Server-side decision latency for an action that is auto-executed or blocked (auth + log + policy + risk + decision), excluding network and execution | p95 < 50 ms | p95 < 30 ms | 8.9, 14.4, 18.9 |
| NFR-02 | Policy evaluation time | p95 < 10 ms | p95 < 5 ms | 6.3.8 |
| NFR-03 | Risk assessment time | p95 < 20 ms | p95 < 10 ms | 7.2.9 |
| NFR-04 | SDK overhead added to a governed tool call (client side, excluding server time) | < 5 ms | < 2 ms | 12.1.13 |
| NFR-05 | Throughput | 100 decisions/s sustained | 500 decisions/s sustained; 24h soak without errors or memory growth | 14.4, 18.9 |
| NFR-06 | Live feed delay (action recorded → visible in dashboard) | < 2 s | < 1 s | 13.4.1 |

## Safety and reliability

| ID | Requirement | Target | Verified by |
|---|---|---|---|
| NFR-07 | **Fail closed.** If any part of the decision path (DB, Redis, policy, risk, gateway) fails or times out, the action is denied, never allowed. The SDK default is also fail closed. | 100% of failure-injection tests deny | 8.5, 12.1.10, 14.3, 18.12 |
| NFR-08 | Kill switch time-to-effect (suspend issued → new actions from that agent rejected everywhere) | < 2 s | 11.12 |
| NFR-09 | Availability of the decision API | MVP: best effort, single instance. v1: 99.9% monthly with 2+ instances | 18.10, 18.11 |
| NFR-10 | Recovery | RPO ≤ 15 min, RTO ≤ 1 h (v1) | 3.2.6, 18.11 |
| NFR-11 | No action can be executed through the gateway without a valid decision and single-use execution token | 0 bypasses in the bypass test suite | 10.3.3 |
| NFR-12 | Decisions are deterministic: same action + same policy version + same weights + same agent state → same decision | 100% in replay tests | 7.2.7, 8.7 |

## Security

| ID | Requirement |
|---|---|
| NFR-13 | All traffic over TLS 1.2+ outside local development. mTLS option between SDK and server in v1. |
| NFR-14 | API keys and passwords stored only as salted hashes (argon2id or bcrypt). Gateway-held credentials encrypted at rest. |
| NFR-15 | Secrets never appear in logs or the audit trail (redaction at log time; structured logging with a deny-list). |
| NFR-16 | The audit log is append-only and hash-chained; tampering is detectable by the verification tool. |
| NFR-17 | Agents can never call admin endpoints (policy changes, approvals, kill switch). Enforced by separate credential types and RBAC. |
| NFR-18 | Dependency and container vulnerability scanning on every PR; no known critical vulnerabilities at release. |
| NFR-19 | OWASP ASVS Level 2 controls for the API and dashboard by v1 (security review in 14.5 and 18.2). |

## Data

| ID | Requirement | Target |
|---|---|---|
| NFR-20 | Audit log retention | Default 365 days, configurable (OQ-19) |
| NFR-21 | Audit log volume | Handle 10 million action records with query p95 < 1 s for filtered, paginated queries |
| NFR-22 | Data model is tenant-ready | Every business table has a tenant/organisation ID from the first migration, even though MVP is single tenant |
| NFR-23 | Exports | CSV and JSON, up to 1 million rows per export (streamed) |

## Usability and developer experience

| ID | Requirement | Target |
|---|---|---|
| NFR-24 | Time for a developer to govern an existing LangChain agent following the quickstart | ≤ 10 minutes |
| NFR-25 | Time for an approver to understand and decide a typical approval | Median ≤ 60 s (measured in pilot) |
| NFR-26 | Every blocked or rejected action returns a machine-readable error code and a human-readable reason | 100% of error paths |
| NFR-27 | Dashboard supports the latest two versions of Chrome, Firefox, Edge and Safari; usable at 1280 px width and above | — |
| NFR-28 | Accessibility | WCAG 2.1 AA for core flows (approvals, kill switch) by v1 |

## Operability and portability

| ID | Requirement |
|---|---|
| NFR-29 | Runs with one command locally (`docker compose up`). |
| NFR-30 | Cloud-neutral: no dependency on a specific cloud provider's managed services. |
| NFR-31 | The platform exposes its own metrics (Prometheus format), traces (OpenTelemetry) and health/readiness endpoints. |
| NFR-32 | Configuration through environment variables and files; secrets from a secrets manager or environment, never in the repo. |
| NFR-33 | Database migrations are versioned and reversible; upgrades between minor versions require no manual data changes. |

## Compatibility

| ID | Requirement |
|---|---|
| NFR-34 | Python SDK supports Python 3.11, 3.12 and 3.13. |
| NFR-35 | The governance API is versioned (`/v1/...`); breaking changes only in a new major version. |
| NFR-36 | Framework adapters are tested in CI against the latest and previous minor version of each framework (17.12). |
