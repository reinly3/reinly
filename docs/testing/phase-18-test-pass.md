# Phase 18 full test pass (task 18.19)

- **Date:** 2026-12-22.
- **Code tested:** `main` plus the three open Phase 18 PRs merged together in a scratch branch (#96 TLS/retention/quotas, #97 performance/resilience, #98 operations). I resolved the merge conflicts myself; see §4.
- **Environment:** a 2-CPU development container: PostgreSQL 16, Redis 7, Python 3.13, Node 22, Chrome for Playwright.

## 1. What was run

| Level | Suite | Result |
|---|---|---|
| Unit | Backend `pytest -m "not integration"` | **794 passed** |
| Integration | Backend `pytest -m integration`, fresh database | **360 passed, 1 failed** → after the fix in §3.2, the failing test passes |
| Unit | Python SDK, core (no frameworks) | 56 passed, 7 skipped (framework tests) |
| Unit and framework | Python SDK with every framework installed (`REINLY_REQUIRE_FRAMEWORKS=1`) | **81 passed** |
| Unit | TypeScript SDK `npm run check` | 19 passed |
| Unit and component | Dashboard `npm run check`, plus production build | 89 passed, build OK |
| End-to-end (browser) | Dashboard Playwright against a live API + gateway | **11 passed** |
| System | `scripts/system_check.py` (new) against a live API + gateway + dashboard: 22 checks across sign-in, agents, decisions, approvals, kill switch, audit, costs, analytics and metrics | **22/22 passed** after the fix in §3.1 |
| System | Python SDK against the live stack: propose, run, `governed()` | Passed after the fix in §3.1 |
| Operations | Admin CLIs on the live database: privacy purge (dry run), export-user, tenancy list, audit verify | All worked |
| Manual tools | `scripts/try_action.py` and `scripts/admin_tool.py` (new) against the live stack | All commands worked |

## 2. Test types covered

| Type | Where |
|---|---|
| Unit | `backend/tests/unit`, `sdk-python/tests/unit`, `sdk-typescript/test`, `dashboard/src/**/*.test.tsx` |
| Integration (real PostgreSQL and Redis) | `backend/tests/integration`, 360 tests |
| Contract (responses against the OpenAPI design) | `assert_matches` throughout the integration suite; `dashboard` `check:api` |
| End-to-end and accessibility | `dashboard/e2e` (Playwright and axe) |
| System (real processes over HTTP) | `scripts/system_check.py`; `test_multi_instance.py` (two API processes) |
| Security | `test_prompt_injection.py`, `test_shell_evasion.py`, `test_secrets_hygiene.py`, `test_tenant_isolation.py`, `test_tls.py`, `test_sso.py` |
| Resilience | `test_failure_injection.py`, `scripts/chaos_test.py`, `scripts/backup_restore_drill.py` |
| Performance | `test_performance.py` (statement count, index coverage), `scripts/load_test.py` |
| Manual acceptance | `docs/testing/team-testing-guide.md` (new): 69 steps in 15 areas, with a sign-off sheet |

## 3. Bugs found

### 3.1 Agents never saw what their action produced (major, fixed in this PR)

**What happened.** In gateway mode, the gateway runs the action and stores its output: the file content, the command's stdout and stderr, the HTTP body, the query rows. But the API dropped all of it when answering. `ExecutionResultOut` only had status, timing and codes, even though the API design (`ExecutionResult` in `openapi.yaml`) promises `stdout`, `stderr`, `response_body`, `rows` and `content`.

**The effect.** An agent asked to read a file got "succeeded" and nothing else. Every framework adapter in gateway mode handed the model an empty result. For a governance layer whose main mode is the gateway, that makes the product unusable for real work.

**Why the tests missed it.** The SDKs' mock servers return these fields as the design says, so every SDK and adapter test passed. The backend tests checked the output in the database, not in the response. The contract tests accept a response that *leaves out* optional fields. Only a real agent talking to a real API and gateway shows the gap, which is what the new system check does.

**The fix.** `result_out` maps each executor's output keys to the documented fields, and gateway errors now fill `error_message`. Tests:
- `tests/unit/test_result_out.py` (6 cases, one per executor, plus purged and error). All 6 fail without the fix.
- `test_low_risk_action_executes_in_one_round_trip` now also checks the content in the response and on a later read.
- System check 4.1 fails if the content doesn't come back.

### 3.2 Two Phase 18 PRs interacted: the statement-count guard (fixed in #97)

#97 bounds a LOW proposal at 28 SQL statements. #96 adds a pending-approval quota with one indexed count before the proposal is logged, so with both merged a proposal runs 29. The guard in #97 now adds one statement when the quota setting exists, so it stays exact whichever PR merges first.

### 3.3 Flaky under load: the rate limiter's Redis timeout (reported, not changed)

In one full integration run, `test_sso.py::test_forged_signature_and_weak_algorithms_are_refused` got a 503. The rate limiter's Redis call took longer than `REINLY_REDIS_TIMEOUT_MS` (200 ms) while the 2-CPU container was saturated, and the limiter failed closed. The test passed 3 times out of 3 on its own and in the other full runs.

The same happened once in CI on #97 (`test_gateway.py`, "rate limiter unavailable"). **Test fix (this PR):** the integration tests' settings use a 2-second Redis timeout. No test measures the timeout, and Redis outages are tested with servers that are actually down.

This is correct fail-closed behaviour. In production, though, a Redis latency spike above 200 ms turns into 503s for every request. **Decision for the team:** keep 200 ms (fast refusal), or raise it (for example to 500 ms) for production. #98's `ReinlyRateLimiterBackendErrors` alert makes it visible either way.

### 3.4 Found earlier in Phase 18 (already fixed in their PRs)

| Bug | Severity | PR |
|---|---|---|
| Deny rules dodged by `/bin/rm`, newlines, quotes, `sh -c`: blocked actions became approvals | High | #95 (merged) |
| Migrations switched off every application logger when run in-process, blinding log tests | Medium | #95 (merged) |
| The request's database commit ran after the response, so a failed commit was answered as success | High | #92/#94 (merged) |
| The shared-Redis rate-limit test was flaky at minute boundaries | Low | #97 |

## 4. Merge notes for #96, #97 and #98

Merged together, the three PRs conflict in five places, all mechanical:

| File | Conflict | Resolution |
|---|---|---|
| `actions/router.py` | #96 adds a quota check to `propose_action`; #98 adds a metrics counter | Keep both. The signature takes `container` and `request` |
| `core/container.py` | #96 `_gateway_verify`; #98 `metrics` | Keep both fields |
| `workers.py` | #96 `purge_private_data`; #98 `snapshot_metrics` | Keep both functions and both loops |
| `CHANGELOG.md` | Each adds a section at the top | Keep all sections |
| `docs/security/threat-model.md` | #96 and #98 both edit T-13/T-14 | #96's T-13 row and #98's T-14 row |

**Recommended merge order:** #96 → #97 → #98 → this PR. After each merge I can update the next branch so its conflicts are already resolved when you merge it.

## 5. Not covered by this pass

- A real Kubernetes install of the Helm chart. Only lint and render run in CI.
- The 24-hour soak and the 500 decisions/s load test. Both need a server.
- SSO, Slack and SIEM against real providers. These are tested with fakes in CI.
- The external penetration test (18.2).
- Manual exploratory testing by the team. That's what the testing guide is for.
