# MVP test report (Phase 14: 14.1–14.4, 14.6)

Status: first run, 2026-12-21. Re-run the load test (§4) on the staging VM once it exists; the numbers below come from a 2-CPU development container.

## 1. End-to-end scenarios across all risk categories (14.1)

`backend/tests/integration/test_scenarios.py` drives the real API, decision engine, approval service and execution gateway, in process, against a real workspace directory, PostgreSQL and Redis. CI runs it in the `backend integration` job.

| Scenario | What is checked |
|---|---|
| LOW | Runs automatically through the gateway in one round trip. One execution; audit order: proposed → decided → token issued → executed |
| MEDIUM | Waits for a human. Nothing runs and `/execute` is refused before approval. After approval it runs once, and a second `/execute` call doesn't run it again |
| MEDIUM, rejected | Never runs, no execution token is issued, the file is not written |
| HIGH | Needs a flagged approval. Without the typed hash prefix, or with the wrong one, the vote is refused. With it, the action runs |
| PROHIBITED | Blocked by policy even when its risk score is the lowest possible. No token, no execution, `/execute` refused |
| Approval binding | Approving one payload doesn't cover a different payload on the same target |

The dashboard side of the same flows (approve, reject, stop all, suspend one) is covered by the Playwright suite in `dashboard/e2e/` (CI job `Dashboard end-to-end and accessibility`).

## 2. Multi-agent scenario (14.2)

`test_two_agents_on_a_shared_resource` and `test_a_child_agent_is_stopped_with_its_parent`:

- Two agents read the same file at the same time. Each gets its own action, token and execution.
- Identical payloads from two agents are separate actions with different hashes (the hash includes the agent), each needing its own approval.
- Agent B can't see (404) or run (404) agent A's approved action.
- Suspending A refuses A's new proposals and its approved-but-unrun action (403). B carries on, and B's pending approval is untouched.
- Suspending a parent also stops its child agent.

## 3. Failure injection: fail closed (14.3, NFR-07)

`backend/tests/integration/test_failure_injection.py` breaks one dependency of a running API at a time.

| Component | Failure | Result | Test |
|---|---|---|---|
| PostgreSQL | Unreachable | `503 GOVERNANCE_UNAVAILABLE` for proposals, approvals and kill-switch reads | `test_database_down_*` |
| PostgreSQL | Slow (table locked) | Times out at `REINLY_DB_STATEMENT_TIMEOUT_MS`, then 503. It doesn't hang | `test_slow_database_times_out_and_refuses` |
| Redis | Unreachable, rate limiting on (default) | 503 (rate limiter fails closed) | `test_redis_down_refuses_requests_while_rate_limiting_is_on` |
| Redis | Unreachable, rate limiting off | Kill switch falls back to PostgreSQL. A stop engaged while Redis is down still refuses agents (403) | `test_redis_down_falls_back_to_postgres_for_the_kill_switch` |
| Redis and PostgreSQL | Both unreachable | Refused | `test_redis_and_postgres_down_refuses` |
| Gateway | Connection refused, 500, garbage, empty success | Action `failed`, never `succeeded` | `test_gateway_failures_never_report_success` |
| Gateway | Timeout | Action stays `executing` (outcome unknown), never `succeeded`. See defect D4 | same |
| Policy engine | Error or timeout | Blocked with `GOVERNANCE_ERROR` | `test_actions.py`, `test_decisions.py::test_engine_error_blocks_without_a_decision` |
| Risk engine | Scoring error | Blocked | `test_risk.py::test_a_scoring_failure_blocks` |
| SDK | Server unavailable | Raises; never runs the tool (unless `REINLY_ENV=local` with `raise_only_in_dev`) | `sdk-python/tests` |

All 11 failure-injection tests pass: 100 % of the injected failures deny, which meets the NFR-07 target.

## 4. Load test baseline (14.4)

Script: `scripts/load_test.py` (see its docstring for usage). Each agent proposes on a schedule: 80 % LOW file reads (allowed, no gateway) and 20 % writes to `.env` (denied by the default pack). Halfway through, one agent is suspended to measure the kill switch under load.

**Environment:** a development container with 2 CPUs. The load generator, API (uvicorn), PostgreSQL 16 and Redis 7 all share those 2 CPUs. Background workers (audit sealer, outbox relay) are running. This is a pessimistic setup; treat the numbers as a floor, not a capacity figure.

| Run | Throughput | Client p50 / p95 / p99 | Decision time (policy + risk + decision) p50 / p95 | Kill switch time-to-effect |
|---|---|---|---|---|
| Light: 2 agents, 5/s, 1 API worker | 5/s, 0 errors | 42 / 52 / 58 ms | 12 / 16 ms | 66 ms |
| Target: 20 agents, 100/s, 1 API worker | **34/s**, 0 errors | 570 / 730 / 806 ms | 135 / 182 ms | 1.17 s |
| Target: 20 agents, 100/s, 2 API workers | **51/s**, 0 errors | 378 / 618 / 961 ms | 89 / 157 ms | 0.99 s |

Against the targets:

- **NFR-01** (server decision latency p95 < 50 ms): **met at light load** (server request time p95 61 ms, of which decision time 16 ms). **Not met at saturation**, where requests queue for CPU.
- **NFR-05** (100 decisions/s sustained): **not met on this machine.** Throughput is CPU-bound and grew from 34/s to 51/s with a second worker on the same 2 CPUs. Each proposal costs about 25–30 ms of CPU across the API and PostgreSQL.
- **NFR-08 / SM-07** (kill switch < 2 s): **met under load** (1.2 s worst case).
- **Errors:** none in any run.

Also observed: under the burst, the behavioural risk rules (`agent.rate_spike`, `agent.high_denial_rate`) moved most reads from LOW to MEDIUM. That's working as designed, but it means a realistic load test needs agents at realistic per-agent rates.

**Where the CPU goes** (counted per proposal, in process): **36 SQL statements**:
- 8 inserts: audit log and outbox, about 4 events each;
- 3 audit-seal updates by the background sealer;
- the same tenant, agent, policy-set, target and label lookups each read twice;
- the remainder: action insert, decision insert, status updates, kill-switch read, roles, behaviour counters.

The policy and risk configs are already cached per version.

## 5. Defects found and their status (14.6)

| ID | Severity | Defect | Status |
|---|---|---|---|
| D1 | High | The container image had no time zone data, so `/v1/metrics/overview` returned 422 for every browser time zone | **Fixed** in #86 (`tzdata`, container smoke check) |
| D2 | Medium | `last_action_at` was never filled in on agents (the dashboard showed "—") | **Fixed** in this PR (computed from `actions`, uses the existing index), with a regression test |
| D3 | High | Throughput below NFR-05 on 2 CPUs. The decision path does about 36 SQL statements per proposal | **Open.** Proposed fixes: batch the audit and outbox inserts per request; do the shared lookups once per request; re-measure on staging hardware. They touch the decision path, so each needs its own reviewed PR with the fail-closed tests. Planned for 18.9, or earlier if staging confirms the gap |
| D4 | Medium | A gateway timeout leaves the action `executing` indefinitely (outcome unknown). Nothing reconciles it | **Open** (already noted in 19-execution-gateway.md). Needs a reconciler that asks the gateway journal and settles the action |
| D5 | Medium | The approval detail API returns `confirmation_hint`, which is the phrase a flagged approval must type | **Open:** decision for the team (remove the field, or keep it for API clients) |
| D6 | High | SSE streams raised on idle Redis reads after 200 ms | **Fixed** in #85 |
| D7 | Low | Flaky kill-switch test (no `ORDER BY`) | **Fixed** in #85 |
| D8 | Low | A file write into a missing directory fails with `EXECUTION_FAILED` and no error message | **Open**, cosmetic: the gateway should say "directory does not exist; set create_dirs" |
| D9 | Medium | The dashboard isn't packaged for deployment: no container, and the staging Caddy config doesn't serve it | **Open:** add a build step and serve `dashboard/dist` from Caddy with `/v1` proxied (next infra task) |

No critical defects are open. Of the open items, **D3** (throughput) and **D9** (dashboard packaging) block a pilot (14.13); **D4** and **D5** should be decided before it.
