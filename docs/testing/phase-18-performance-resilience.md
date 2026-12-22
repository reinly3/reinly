# Phase 18 performance and resilience report (18.8–18.12)

- **Status:** first run, 2026-12-22, on a development container with **2 CPUs**. The load generator, the API (one uvicorn worker), PostgreSQL 16 and Redis 7 all share those CPUs, so throughput figures are a floor, not a capacity number.
- **What needs a real server:**
  - the 500 decisions/s target;
  - the 24-hour soak;
  - database failover (high availability).
  
  Section 6 lists exactly what to run there.

## 1. Performance tuning (18.8)

**SQL statements per proposal.** The statement count was measured in process with an SQLAlchemy event listener (`backend/tests/integration/test_performance.py`).

| | Statements per LOW proposal |
|---|---|
| Before (Phase 14 measurement, `mvp-test-report.md` §4) | 36, including the background sealer's share |
| Before this change, same method as after | 32 |
| **After** | **28** |

**The four duplicate reads removed.** Each request now reads these once:
- **Targets and resource labels:** read for the policy check, then again for the risk check. Now read once per request (`PolicyService.label_lookup`).
- **Policy set version:** read again by number after compiling the set. Now taken from the request's own lookup (`PolicyService.set_by_number`).
- **Risk configuration:** the current version's row was read twice. Now read once (`RiskService.current_for_decision`).

All four are memoised for one request only, so a policy or configuration change still takes effect on the very next request. `test_a_low_proposal_uses_a_bounded_number_of_statements` fails if a change pushes the count above 28.

**Indexes.** Ten hot queries were checked with sequential scans switched off: the agent behaviour counters, the dashboard action list, the open-actions sweep, pending approvals, decisions by category, the kill switch state, unsealed audit rows, audit by subject, the unpublished outbox and usage by tenant. All have an index path; no index was missing. `test_hot_queries_have_an_index` keeps it that way.

**Effect on the decision path.** Load test, same stack, same data, 20 agents asking for 100 proposals/s for 60 s:

| Code | Throughput | Decision time (policy + risk + decision) mean / p95 / p99 | Server request p95 |
|---|---|---|---|
| `main` before this PR | 50.2/s | 88.7 / 127.3 / 208.6 ms | 637 ms |
| This PR (run 1) | 51.0/s | 68.5 / 89.3 / 102.3 ms | 491 ms |
| This PR (run 2) | 49.8/s | 69.5 / 94.1 / 116.4 ms | 525 ms |

- **Decision time** dropped by about **22 % (mean) and 27 % (p95)**.
- **Throughput did not change**, because the machine is CPU-bound with everything on 2 CPUs. Throughput needs more CPUs or more API workers, which section 6 covers.

## 2. Load and soak (18.9, local part)

**Soak, 8 minutes**: 10 agents at 20 proposals/s, 9,610 decisions, **0 errors**.

| Measure | Result |
|---|---|
| Client round trip p50 / p95 / p99 | 60 / 136 / 176 ms |
| Decision time p50 / p95 / p99 | 12.7 / 29.4 / 39.5 ms |
| Kill switch time-to-effect under load | 79 ms |
| API memory (RSS), sampled every 30 s | 139.97 MB → 140.03 MB (flat; no growth) |

At a realistic rate, decisions meet NFR-01 (server decision latency p95 < 50 ms). The 24-hour soak and the 500/s target need the server (§6).

## 3. Horizontal scaling (18.10)

`backend/tests/integration/test_multi_instance.py` starts **two real API processes**, not two apps in one process, sharing one PostgreSQL and one Redis. It checks:

- An admin token from one instance works on the other. An agent registered through B gets its token from A.
- A risk configuration change made on A decides the next proposal on B **at once**. The caches are keyed by configuration version, so nothing is stale.
- An approval given on A releases the action proposed on B.
- The global kill switch engaged on A stops agents on B **within 2 seconds** (the test fails otherwise).
- 60 concurrent proposals split across both instances, with **both audit sealers running**, leave one valid hash chain.

**Rate limits and quotas** are counted in Redis, so they are shared by every instance. The flaky unit test that showed this, `test_limit_applies_across_app_instances_sharing_redis`, used the wall clock and sometimes straddled a minute boundary. It now uses a fixed clock.

## 4. Backup and restore drill (18.11)

`scripts/backup_restore_drill.py` does four things:
1. Backs up with `infra/scripts/db-backup.sh`.
2. Restores into an empty database with `db-restore.sh`.
3. Checks **every table's row count**.
4. Verifies **every tenant's audit hash chain and signed checkpoints** on the copy.

CI now runs it in the backend integration job, replacing the old tenant-count check.

| Database | Rows | Backup size | Backup | Restore (RTO for this size) | Checks | Result |
|---|---|---|---|---|---|---|
| Integration-test database | 1,403 | 0.2 MB | 0.1 s | 0.25 s | 0.4 s | Passed |
| After the load and chaos runs | 358,513 | 18.6 MB | 1.0 s | 2.8 s | 7.6 s | Passed |

**Negative control.** One sealed audit row in the restored copy was edited (triggers disabled as a superuser). Verification then reported that tenant as failed, so the drill detects a damaged copy.

## 5. Chaos tests (18.12)

`scripts/chaos_test.py` keeps agents proposing against a running API while dependencies are stopped and restarted. A run passes only if all of these hold:

- every reply is 200/202/403/429/503, never a 500;
- nothing is approved while the global stop is engaged;
- the API recovers after each outage;
- no action is left in `proposed`/`evaluating`;
- every audit chain verifies.

| Run | What broke | Replies | Approved while stopped | Recovery | Actions left in flight | Audit |
|---|---|---|---|---|---|---|
| 1 | Global stop engaged, then **Redis shut down** for 8 s and restarted; then **PostgreSQL fast-stopped** for 8 s and restarted | 95× 200, 1,021× 202, 106× 403, 1,393× 503; **no unsafe reply** | 0 | Redis 0.12 s, PostgreSQL 0.21 s | 0 | Passed |
| 2 | **API process killed with SIGKILL** mid-load, then restarted | 95× 200, 475× 202, 25 connection errors while it was down | 0 | 1.4 s | 0 | Passed |

Run 2 shows that a request cut off mid-transaction leaves nothing half-done: the database rolls it back, and the agent sees a connection error (the SDK fails closed).

Many replies are 202 because, under a burst, the behavioural risk rules move reads from LOW to MEDIUM. That is designed behaviour, already noted in `mvp-test-report.md`.

## 6. To run on a real server

| Task | What to run | Pass criteria |
|---|---|---|
| 18.9 target load | `scripts/load_test.py --agents 100 --rate 500 --seconds 600` with 4+ API workers, PostgreSQL on its own host, and quotas raised (`REINLY_TENANT_ACTIONS_PER_MINUTE=60000`) | 500/s sustained, 0 errors, decision p95 < 50 ms |
| 18.9 soak | The same script at 50/s for 24 h, sampling API RSS and PostgreSQL size hourly | No error-rate or latency drift, flat memory |
| 18.11 HA | A PostgreSQL primary with a streaming replica; promote the replica mid-load; then the drill on the promoted database | Proposals refused (503) during the switch, then normal; drill passes |
| 18.12 on the server | `scripts/chaos_test.py` with the server's own stop and start commands (systemd or `docker compose`) | As in §5 |
