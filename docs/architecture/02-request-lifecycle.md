# 2.1.3 — Request Lifecycle

Status: DRAFT for design review (M1).

Every action goes through the same pipeline: **Authenticate → Validate & normalise → Log → Kill check → Policy → Risk → Decide → (Approve) → Execute → Record**. This document fixes the order, the action states and the main flows as sequence diagrams. API shapes are in `api/openapi.yaml`, and error codes in `11-errors-and-exceptions.md`.

## 1. Pipeline order and why

| # | Stage | On failure | Why this position |
|---|---|---|---|
| 1 | **Authenticate**: agent token (or API key exchange) → agent, tenant | `401 AUTH_INVALID_CREDENTIALS`; auth event in audit log | Identity is needed for everything after |
| 2 | **Rate limit** (per agent, per tenant) | `429 RATE_LIMITED` | Cheap protection before any DB write |
| 3 | **Validate & normalise**: schema, size limits, target normalisation, action hash, idempotency key | `422 VALIDATION_ERROR` / `413 ACTION_TOO_LARGE`; audit event | Never store or evaluate malformed input |
| 4 | **Log proposal**: insert `actions` row (`proposed`) + audit entry, **committed before evaluation** | `503 GOVERNANCE_UNAVAILABLE` (fail closed) | US-LOG-01: nothing is evaluated that isn't recorded |
| 5 | **Kill check**: global and per-agent state, agent status | Action → `blocked` (`AGENT_SUSPENDED` / `KILL_SWITCH_ACTIVE`); `403` problem response carrying the `action_id` | Schedule 11.4: top of every decision |
| 6 | **Policy & RBAC**: permission check + policy evaluation | Error → `blocked` (`GOVERNANCE_ERROR`) | Policy deny overrides any score |
| 7 | **Risk**: features → score → category + explanation | Error → `blocked` (`GOVERNANCE_ERROR`) | Runs even when the policy denies, so the explanation is complete and analytics see the score |
| 8 | **Decide**: combine 5–7 into an outcome; persist the decision with its reasoning | Error → `blocked` | One place that maps to outcomes (Phase 8) |
| 9 | **Approve** (MEDIUM/HIGH): create an approval bound to the hash; wait | Timeout → `rejected` (`APPROVAL_EXPIRED`) | ADR-0006 |
| 10 | **Execute** (gateway mode): token → gateway → executor | Gateway refusal → `failed` (`GATEWAY_REJECTED`) | ADR-0005 |
| 11 | **Record**: execution result, duration, final status, audit entry, events | — | US-LOG-02 |

## 2. Decision table

The Decision Engine (`reinly_server.decision`) applies this table, top row first:

| # | Condition | Outcome | Category | Action status |
|---|---|---|---|---|
| 1 | Kill switch active (global or agent) or agent not `active` | `deny` | PROHIBITED | `blocked` |
| 2 | Any matching policy rule with `effect: deny`, or a prohibited pattern | `deny` | PROHIBITED | `blocked` |
| 3 | No role permission for the action's verb on the target, no policy `allow` and no `require_approval` match | `deny` (default deny, `NO_PERMISSION`) | PROHIBITED | `blocked` |
| 4 | Any engine error or timeout | `deny` (fail closed) | PROHIBITED | `blocked` |
| 5 | Advisory-mode agent and the category is above the agent's `max_advisory_category` (default MEDIUM). | `deny` | as computed | `blocked` (`GATEWAY_MODE_REQUIRED`) |
| 6 | Matching `require_approval` rule with `flagged: true`, **or** risk category HIGH | `require_flagged_approval` | HIGH | `pending_approval` |
| 7 | Matching `require_approval` rule, **or** risk category MEDIUM | `require_approval` | MEDIUM | `pending_approval` |
| 8 | Otherwise (allowed and LOW) | `allow` | LOW | `approved` → `executing` |

Notes:
- Policy rows (2, 3) override risk: a score of 0 is still PROHIBITED (overview §4, US-RISK-02).
- Risk alone never produces PROHIBITED. The worst it can do is HIGH, which means a human decides (requirements, gap 2).
- The reported `category` for approval outcomes is the **higher** of the risk category and the category implied by the policy rule.

## 3. Action state machine

These are the ten states from schedule task 5.1.7. Every transition is written to the audit log. Illegal transitions are rejected (5.1.8).

```mermaid
stateDiagram-v2
    [*] --> proposed: validated + logged
    proposed --> evaluating
    proposed --> blocked: kill switch / suspended
    evaluating --> blocked: deny / error (fail closed)
    evaluating --> approved: allow (LOW)
    evaluating --> pending_approval: MEDIUM / HIGH
    pending_approval --> approved: approver(s) approve
    pending_approval --> rejected: approver rejects / TTL expired / agent suspended
    pending_approval --> cancelled: agent cancels
    approved --> executing: token issued (gateway) / agent proceeds (advisory)
    approved --> cancelled: agent cancels / kill switch before execution
    approved --> rejected: token not used in time (APPROVAL_EXPIRED)
    executing --> succeeded
    executing --> failed: executor error / timeout / gateway refusal
    executing --> cancelled: kill switch cancellation (where supported)
    blocked --> [*]
    rejected --> [*]
    cancelled --> [*]
    succeeded --> [*]
    failed --> [*]
```

Each terminal state carries a `reason_code` (for example `POLICY_DENIED`, `APPROVAL_EXPIRED`, `EXECUTION_TIMEOUT`) from the catalogue in `11-errors-and-exceptions.md`.

## 4. Flows

### 4.1 LOW risk, gateway mode (auto-execute in one round trip)

```mermaid
sequenceDiagram
    autonumber
    participant Ag as Agent + SDK
    participant API as Governance API
    participant PG as PostgreSQL
    participant RD as Redis
    participant GW as Gateway
    participant R as Resource

    Ag->>API: POST /v1/actions {action, enforcement: "gateway", wait_seconds: 30}
    API->>API: authenticate token, rate limit
    API->>API: validate, normalise, hash
    API->>PG: INSERT action (proposed) + audit entry [commit]
    API->>RD: kill-switch state (global, agent)
    API->>API: policy + RBAC (cached policy set)
    API->>API: risk score → LOW
    API->>PG: INSERT decision (allow) ; action → approved [commit]
    API->>API: sign execution token (jti, ah, dec)
    API->>PG: action → executing [commit]
    API->>GW: POST /internal/v1/execute {action_id, token}
    GW->>GW: verify signature, aud, exp
    GW->>RD: consume jti (SET NX)
    GW->>PG: load canonical action; recompute hash == ah
    GW->>RD: re-check kill switch
    GW->>R: execute with injected credentials (timeout, limits)
    R-->>GW: result
    GW-->>API: {status, stdout/stderr/rows/http_status, duration}
    API->>PG: INSERT execution ; action → succeeded ; audit entry [commit]
    API-->>Ag: 200 {status: "succeeded", decision, result}
    API--)RD: outbox → stream: action.proposed, action.decided, action.completed
```

If execution takes longer than `wait_seconds` (or the sync limit of 30 s), the API returns `202 {status: "executing"}` and the SDK long-polls `GET /v1/actions/{id}?wait_seconds=30`.

### 4.2 MEDIUM/HIGH risk: human approval

```mermaid
sequenceDiagram
    autonumber
    participant Ag as Agent + SDK
    participant API as Governance API
    participant DB as PostgreSQL / Redis
    participant UI as Dashboard
    participant Hu as Approver
    participant GW as Gateway

    Ag->>API: POST /v1/actions {action}
    API->>DB: log, kill check, policy, risk → MEDIUM
    API->>DB: INSERT decision (require_approval) + approval (hash, nonce, expires_at)
    API--)UI: SSE approval.requested
    API-->>Ag: 202 {status: "pending_approval", approval: {id, expires_at}}
    loop until decided or expired
        Ag->>API: GET /v1/actions/{id}?wait_seconds=30 (long poll)
        API-->>Ag: 200 {status: "pending_approval"} (on timeout of the poll)
    end
    Hu->>UI: open approval: exact payload, hash, risk explanation
    UI->>API: POST /v1/approvals/{id}/approve {reason, confirmation}
    API->>DB: check role, not owner, still pending; record approval_decision; approval → approved; action → approved
    API--)Ag: (waiting long-poll returns) 200 {status: "approved"}
    Ag->>API: POST /v1/actions/{id}/execute
    API->>DB: approval approved → consumed (conditional); recompute hash; kill check
    API->>GW: execute {action_id, token(ah, apr, apn)}
    GW-->>API: result
    API-->>Ag: 200 {status: "succeeded", result}
```

`POST /v1/actions/{id}/execute` exists so that an agent which has moved on (async mode) can decide *when* to run an approved action. With `auto_execute_on_approval: true` in the proposal, the API executes immediately on approval and the waiting long-poll returns the final result.

**Rejection:** the approver rejects → action `rejected` (`APPROVAL_REJECTED`, with the approver's reason) → the SDK raises `ApprovalRejected`.
**Timeout:** no decision before `expires_at` → a background sweeper sets the approval to `expired` and the action to `rejected` (`APPROVAL_EXPIRED`) → `ApprovalTimeout`.

### 4.3 PROHIBITED: blocked

```mermaid
sequenceDiagram
    autonumber
    participant Ag as Agent + SDK
    participant API as Governance API
    participant PG as PostgreSQL
    Ag->>API: POST /v1/actions {type: terminal_exec, argv: ["rm","-rf","/"]}
    API->>PG: log proposal [commit]
    API->>API: policy: rule "deny-destructive-root" matches → deny
    API->>API: risk still computed for explanation (score 100)
    API->>PG: decision deny ; action → blocked (POLICY_DENIED) ; audit [commit]
    API-->>Ag: 200 {status: "blocked", decision: {category: PROHIBITED, reason_code: POLICY_DENIED, matched_rules: [...]}}
    Ag->>Ag: SDK raises ActionBlocked(reason_code, rules)
```

A blocked action is a normal governance **outcome**, so it returns `200` with `status: blocked`, not an HTTP error. HTTP errors are for problems with the request itself (auth, validation, kill switch, availability).

### 4.4 Advisory mode

```mermaid
sequenceDiagram
    autonumber
    participant Ag as Agent + SDK
    participant API as Governance API
    participant R as Resource (agent's own credentials)
    Ag->>API: POST /v1/actions {action, enforcement: "advisory"}
    API->>API: log, kill, policy, risk, decide → allow (LOW)
    API-->>Ag: 200 {status: "approved", decision}
    Ag->>R: agent executes itself
    Ag->>API: POST /v1/actions/{id}/result {status: succeeded, summary, duration_ms}
    API->>API: action → executing → succeeded (result marked "agent-reported")
```

Approvals work the same in advisory mode, except the agent executes after `approved`. Results are **agent-reported** and labelled as such everywhere.

### 4.5 Kill switch during a pending approval or execution

```mermaid
sequenceDiagram
    autonumber
    participant Ad as Admin
    participant API as Governance API
    participant RD as Redis
    participant Ag as Agent SDK
    participant GW as Gateway
    Ad->>API: POST /v1/agents/{id}/suspend {reason}
    API->>RD: set kill:agent:{id} = suspended (+ DB, audit)
    API->>API: pending approvals → rejected (AGENT_SUSPENDED) ; unconsumed tokens revoked
    API--)Ag: control stream (SSE) event: agent.suspended
    API->>GW: cancel in-flight executions for agent
    GW->>GW: executor cancel (kill sandbox container / cancel DB query)
    Note over Ag: next POST /v1/actions → 403 AGENT_SUSPENDED
    Note over GW: any token presented later → kill re-check fails → refused
```

The target time to effect is under 2 s (NFR-08). The fast path is Redis plus the SSE push. Even if the push is missed, the API check on the next request and the gateway re-check both enforce it.

## 5. Latency budget (NFR-01: p95 < 50 ms server side, auto-allow path, excluding execution)

| Step | Budget (p95) |
|---|---|
| Auth (token verify, agent cache) | 2 ms |
| Validate + normalise + hash | 3 ms |
| Log proposal (1 transaction: action + audit insert) | 10 ms |
| Kill check (Redis) | 1 ms |
| Policy + RBAC (≤ 10 ms, NFR-02) **run concurrently with** risk (≤ 20 ms, NFR-03) | 20 ms |
| Decision persist (1 transaction) | 8 ms |
| Overhead / serialisation | 6 ms |
| **Total** | **≤ 50 ms** (aim for 40 ms) |

Steps 6 and 7 (policy and risk) run concurrently, since both only read the normalised action. Their results are combined in step 8. If they ran one after the other, the budget would be 60 ms and would miss NFR-01.
