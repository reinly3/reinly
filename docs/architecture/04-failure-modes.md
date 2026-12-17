# 2.1.7 — Failure Modes and Fail-Closed Behaviour

Status: DRAFT for design review (M1). Implements NFR-07 and mitigates T-20.

**Principle:** when Reinly cannot be sure an action is allowed, the action does not run. Availability problems become denials, never silent permission. The emergency exception is an explicit, audited, admin-only break-glass procedure (section 4), never automatic.

## 1. Component failure matrix

| Failure | Detected by | Behaviour | Agent sees | Recovery |
|---|---|---|---|---|
| **Governance API unreachable** (network, down, DNS) | SDK: connect/read timeout (default 5 s connect, 10 s read) | SDK **fails closed**: the governed call is not executed | `GovernanceUnavailable` exception | SDK retries idempotent calls with backoff (max 3); circuit breaker opens for 30 s (12.1.11) |
| **PostgreSQL down or slow** | API: query timeout (2 s on the decision path) | Proposal cannot be logged → **no evaluation** | `503 GOVERNANCE_UNAVAILABLE` | Readiness probe fails, so the load balancer stops routing; alert |
| **PostgreSQL commit fails after a decision** | API | Decision not recorded → treated as not made; no execution token issued | `503 GOVERNANCE_UNAVAILABLE` | Agent may retry with the same idempotency key |
| **Redis down** | API: Redis error/timeout (50 ms) | Kill-switch fast path unavailable → **fall back to PostgreSQL** `kill_switch_state` (authoritative). If both are unavailable → deny. Rate limiting unavailable → deny (configurable to "log-only" for dev). | Usually nothing (slower); otherwise 503 | Alert; caches rebuild on reconnect |
| **Policy cache stale or invalidation lost** | Version check: each evaluation compares the cached policy-set version with `policy_sets.current_version` (Redis key, PostgreSQL fallback) | Reload before evaluating; if reload fails → deny | Nothing, or 503 | — |
| **Policy engine exception** (bad policy, bug) | try/except at the engine boundary | Action `blocked` with `GOVERNANCE_ERROR`; error logged with policy ID | `status: blocked` | Fix the policy; `POST /v1/policies/validate` should catch it first |
| **Risk engine exception or timeout** (> 100 ms) | Engine boundary with timeout | `blocked` (`GOVERNANCE_ERROR`). The risk engine never "defaults to LOW". | `status: blocked` | — |
| **Event relay or Redis Streams down** | Outbox backlog metric | Decisions unaffected; dashboard feed delayed | Nothing | Backlog drains on recovery |
| **Gateway unreachable** | API: connect timeout (2 s) | No execution; action `failed` (`EXECUTOR_UNAVAILABLE`); token never used, expires in 60 s | `status: failed` → `ExecutionFailed` | Agent may re-propose (new action, new decision) |
| **Gateway cannot verify the token or hash** | Gateway | Refuse; action `failed` (`GATEWAY_REJECTED`); **security alert** | `status: failed` | Investigate: possible tampering |
| **Executor timeout** | Gateway per-action timeout | Kill the sandbox / cancel the query; `failed` (`EXECUTION_TIMEOUT`) | `status: failed` | — |
| **Result recording fails after execution** | Gateway → API callback error | The execution **has happened**: the gateway writes the result to its own `gateway.execution_journal` and retries recording; the action stays `executing` until reconciled | `202 executing`, then the final state | Reconciler job; alert if > 5 min |
| **Clock skew** (token `exp`) | NTP monitoring | Tokens use 60 s lifetimes with 5 s leeway | — | Keep hosts on NTP |
| **Signing key unavailable** | API startup / signing error | No tokens → no executions (`failed`, `EXECUTOR_UNAVAILABLE`); decisions continue | `status: failed` | Restore key; health check reports it |
| **Notification channel down** | Worker | Approvals still visible in the dashboard | — | Retries |

## 2. SDK fail-closed contract

- Default `on_unavailable="deny"`: the governed function is **not** called, and `GovernanceUnavailable` is raised.
- The only alternative is `on_unavailable="raise_only_in_dev"`, which is allowed only when `REINLY_ENV=local`. There is **no** "fail open" option in the SDK. A fail-open choice would be one bad config line away from turning governance off (12.1.10).
- Log-only events (cost usage, heartbeats) may be buffered offline and sent later (12.1.12). Proposals are never buffered.

## 3. Partial failures inside one request

Each request is a chain of short transactions:

1. `T1`: insert action (`proposed`) + audit entry + outbox event.
2. `T2`: insert decision + update action status + (approval) + audit entry + outbox event.
3. `T3`: execution record + final status + audit entry + outbox event.

If the process dies:

- **between T1 and T2:** the action stays in `proposed`/`evaluating`. A reaper marks actions in those states for more than 60 s as `blocked` (`GOVERNANCE_ERROR`), and no token exists. The SDK's request has failed, and it raises `GovernanceUnavailable`.
- **between T2 and the gateway call:** a token was signed but never delivered, and it expires in 60 s. The action stays `approved`, and the reaper later moves it to `rejected` (`APPROVAL_EXPIRED`) if not executed.
- **during execution:** see "Result recording fails" above. The gateway journal is the source of truth for whether it ran.

## 4. Break-glass (deliberately manual)

When Reinly itself is down and production work must continue, the response is **human**, not automatic:

1. A SuperAdmin follows the runbook (14.10) to give a named human operator temporary direct access to the specific resource, outside Reinly.
2. Agents stay blocked. Break-glass is for humans, not for agents.
3. The access and the reason are recorded in the incident log and imported into the audit log after recovery.

There is no configuration flag that makes agents run ungoverned when Reinly is down. This is a deliberate product decision (risk R-10 accepts the availability cost).

## 5. Tests that prove it (from 14.3, 18.12)

For each row in section 1: inject the failure (stop the container, add latency with `tc`, raise inside the engine) and assert that no action reaches `executing`, the agent gets the documented error, and an audit or ops record exists. These tests run in CI against Docker Compose from Phase 14 onward.
