# 2.2.8 — Error Codes and SDK Exception Hierarchy

Status: DRAFT for design review (M1).

## 1. Two kinds of "no"

| Kind | Example | How it's returned |
|---|---|---|
| **Governance outcome**: Reinly evaluated the action and said no | Policy denied, approval rejected, approval expired, execution failed | `200`/`202` with an `ActionStatus` body: `status` ∈ {`blocked`, `rejected`, `cancelled`, `failed`} and a `reason_code` |
| **Request error**: the request couldn't be handled | Bad credentials, invalid action, agent suspended, rate limited, Reinly unavailable | HTTP 4xx/5xx with an **RFC 9457 Problem Details** body (`application/problem+json`) |

Agent suspension and an active kill switch are returned as **request errors** (`403`), because the agent must stop entirely, not just skip one action. The action is still recorded (`blocked`), and the problem body includes its `action_id`.

## 2. Problem Details format

```json
{
  "type": "https://reinly.dev/errors/agent-suspended",
  "title": "Agent is suspended",
  "status": 403,
  "code": "AGENT_SUSPENDED",
  "detail": "Agent agt_01J… was suspended by an administrator at 2026-12-17T06:10:00Z.",
  "instance": "/v1/actions",
  "request_id": "req_01JF…",
  "action_id": "act_01JF…",
  "retryable": false
}
```

`code` is the stable, machine-readable field. SDKs and clients switch on `code`, never on `title` or `detail`. `type` URIs are documented at `https://reinly.dev/errors/<kebab-code>` (docs site, 19.x).

## 3. Code catalogue

### 3.1 Request errors (HTTP problem responses)

| Code | HTTP | Retryable | Meaning |
|---|---|---|---|
| `AUTH_INVALID_CREDENTIALS` | 401 | no | Missing, unknown, revoked or malformed API key or token |
| `AUTH_TOKEN_EXPIRED` | 401 | yes (re-exchange) | Agent token or admin access token expired |
| `AUTH_MFA_REQUIRED` | 401 | no | Reserved for SSO/MFA (beta) |
| `FORBIDDEN` | 403 | no | Authenticated, but the role doesn't allow this endpoint (e.g. Auditor trying to approve) |
| `AGENT_SUSPENDED` | 403 | no | Agent (or its parent) is suspended |
| `AGENT_DEACTIVATED` | 403 | no | Agent permanently deactivated |
| `KILL_SWITCH_ACTIVE` | 403 | no | Global emergency stop is engaged |
| `NOT_FOUND` | 404 | no | Resource doesn't exist *or the caller may not see it* |
| `METHOD_NOT_ALLOWED` | 405 | no | The endpoint exists but not with this HTTP method (response includes `Allow`) |
| `CONFLICT` | 409 | no | Generic state conflict |
| `APPROVAL_ALREADY_DECIDED` | 409 | no | Approval is no longer pending |
| `APPROVAL_SELF_FORBIDDEN` | 403 | no | Approver owns the agent and the policy forbids self-approval |
| `APPROVAL_CONFIRMATION_MISMATCH` | 422 | no | Flagged approval: wrong confirmation phrase |
| `ACTION_NOT_EXECUTABLE` | 409 | no | `/execute` called but the action isn't `approved` (still pending, rejected, consumed …) |
| `IDEMPOTENCY_CONFLICT` | 409 | no | Same idempotency key with a different action body |
| `ACTION_TOO_LARGE` | 413 | no | Action > 1 MiB |
| `VALIDATION_ERROR` | 422 | no | Body fails the schema; `errors[]` lists JSON pointers and messages |
| `TARGET_INVALID` | 422 | no | Normalisation failed (path escapes root, credentials in URL, unknown root/connection/repo) |
| `POLICY_INVALID` | 422 | no | Admin submitted a policy that fails schema or lint errors |
| `RATE_LIMITED` | 429 | yes (after `Retry-After`) | Per-agent or per-tenant limit |
| `GOVERNANCE_UNAVAILABLE` | 503 | yes | Reinly can't make a safe decision right now (DB down, …). **Action must not run.** |
| `INTERNAL_ERROR` | 500 | yes | Unexpected server error; treated as deny |

### 3.2 Outcome reason codes (`ActionStatus.reason_code`)

| Code | Final status | Meaning |
|---|---|---|
| `POLICY_DENIED` | blocked | A policy rule with `effect: deny` matched |
| `PROHIBITED_PATTERN` | blocked | A prohibited command/SQL/path pattern matched |
| `NO_PERMISSION` | blocked | The agent's roles don't grant the verb on the target, and no policy allows it (default deny) |
| `AGENT_SUSPENDED` / `KILL_SWITCH_ACTIVE` | blocked | Recorded on the action when the request was refused for these reasons |
| `GATEWAY_MODE_REQUIRED` | blocked | Advisory agent, but the category requires gateway mode |
| `GOVERNANCE_ERROR` | blocked | Engine error or timeout → fail closed |
| `APPROVAL_REJECTED` | rejected | An approver rejected it (`approval.reason` has their comment) |
| `APPROVAL_EXPIRED` | rejected | No decision before the TTL, or approved but not executed in time |
| `CANCELLED_BY_AGENT` | cancelled | Agent called `/cancel` |
| `CANCELLED_BY_KILL_SWITCH` | cancelled | Kill switch engaged before or during execution |
| `EXECUTION_FAILED` | failed | Executor ran and the operation failed (non-zero exit, SQL error, HTTP 5xx …); details in `result` |
| `EXECUTION_TIMEOUT` | failed | Executor timeout |
| `EXECUTOR_UNAVAILABLE` | failed | Gateway unreachable or no executor for this type/target |
| `GATEWAY_REJECTED` | failed | Gateway refused: token/hash/kill re-check failed (security alert) |

Successful outcomes have `reason_code: null`. `succeeded` means the executor completed. For an HTTP call that returned 4xx, the operation "succeeded" (it ran) and `result.http_status` carries the 4xx. Agents decide what that means.

## 4. SDK exception hierarchy (Python)

```
ReinlyError                                  base for everything the SDK raises
├── ConfigurationError                       bad SDK config (missing URL/key, fail-open requested outside dev)
├── AuthenticationError                      AUTH_INVALID_CREDENTIALS, AUTH_TOKEN_EXPIRED (after one refresh attempt)
├── GovernanceUnavailable                    GOVERNANCE_UNAVAILABLE, INTERNAL_ERROR, network errors, timeouts
├── RateLimited                              RATE_LIMITED (has .retry_after)
├── ActionRejected                           base: the governed call did NOT run because Reinly said no
│   ├── ActionBlocked                        status=blocked (POLICY_DENIED, PROHIBITED_PATTERN, NO_PERMISSION,
│   │                                        GATEWAY_MODE_REQUIRED, GOVERNANCE_ERROR)
│   ├── AgentSuspended                       AGENT_SUSPENDED, AGENT_DEACTIVATED
│   │   └── KillSwitchActive                 KILL_SWITCH_ACTIVE
│   ├── ApprovalRejected                     APPROVAL_REJECTED (has .approver_reason)
│   ├── ApprovalTimeout                      APPROVAL_EXPIRED, or the local wait exceeded its timeout
│   └── ActionCancelled                      CANCELLED_BY_AGENT, CANCELLED_BY_KILL_SWITCH
├── ExecutionError                           the action was authorised; execution failed
│   ├── ExecutionFailed                      EXECUTION_FAILED, EXECUTOR_UNAVAILABLE (has .result)
│   ├── ExecutionTimeout                     EXECUTION_TIMEOUT
│   └── GatewayRejected                      GATEWAY_REJECTED
└── InvalidAction                            VALIDATION_ERROR, TARGET_INVALID, ACTION_TOO_LARGE (has .errors)
```

The four exceptions named in schedule task 12.1.9 (`ActionBlocked`, `ApprovalRejected`, `ApprovalTimeout`, `AgentSuspended`) all exist. They share the `ActionRejected` base, so agent code can write `except ActionRejected` to handle "governance said no" in one place.

Every exception carries `code`, `message`, `action_id` (when known), `request_id`, and the raw `problem` or `status` payload.

### Framework adapters

Adapters turn `ActionRejected` into whatever the framework expects for a failed tool call. For LangChain, that's a `ToolException` with a short message the model can read, such as *"Blocked by governance policy 'deny-prod-db-writes'. Do not retry this action."*. Infrastructure errors (`GovernanceUnavailable`) are re-raised and stop the agent. They are never turned into a "tool failed, try something else" message, because that invites the model to look for a workaround.

## 5. Gateway-internal errors

The gateway's internal API (`/internal/v1/execute`) uses the same Problem Details format with codes `TOKEN_INVALID`, `TOKEN_EXPIRED`, `TOKEN_REPLAYED`, `PAYLOAD_HASH_MISMATCH`, `KILL_SWITCH_ACTIVE`, `TARGET_OUTSIDE_ROOT`, `EXECUTOR_UNAVAILABLE`. The control plane maps all of them except `EXECUTOR_UNAVAILABLE` to the outcome `failed / GATEWAY_REJECTED`, and raises a security alert. Agents never see the internal codes.
