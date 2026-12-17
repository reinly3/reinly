# 2.1.4 — Synchronous vs Asynchronous Paths

Status: DRAFT for design review (M1).

**Rule:** anything that determines *whether an action may run*, or that is needed as evidence for that decision, is **synchronous** and must succeed before the agent gets an answer. Everything else is **asynchronous** and must never delay or change a decision.

## Synchronous (blocks the agent)

| Work | Why synchronous | Store |
|---|---|---|
| Authentication, agent status | Identity for the decision | Redis cache → PostgreSQL |
| Rate limiting | Protects the decision path | Redis |
| Validation, normalisation, hashing | The decision is made on the normalised form | in memory |
| Action record + audit entry for the proposal | Evidence before evaluation (US-LOG-01, SM-01) | PostgreSQL (committed) |
| Kill-switch check | Must be current | Redis (authoritative copy in PostgreSQL) |
| Policy + RBAC, risk scoring, decision | The decision itself | in memory (cached config), PostgreSQL |
| Decision record + audit entry | Evidence for the outcome | PostgreSQL (committed) |
| Approval creation (MEDIUM/HIGH) | The agent needs the approval ID | PostgreSQL |
| Token issue and consumption, gateway verification | Part of the authorisation | PostgreSQL + Redis |
| Execution of short actions (≤ 30 s) | The agent is waiting for the result anyway | Gateway |
| Execution result + final audit entry | Evidence; status shown to the agent | PostgreSQL |

## Asynchronous (queued, never blocks a decision)

| Work | Mechanism | Delivery | If it fails |
|---|---|---|---|
| Live dashboard events | **Transactional outbox** (`outbox_events` row written in the same transaction as the state change) → relay → Redis Stream → SSE | At least once, ordered per stream, consumers dedupe by event ID | Events delayed; the dashboard catches up from the stream or by re-querying. Decisions unaffected. |
| SDK control channel (kill switch push) | Same outbox → `control:{agent}` stream → SSE | At least once | The SDK also polls every 5 s; the API and gateway still enforce on every request |
| Approval notifications (webhook, email later) | Outbox → notification worker with retries and backoff | At least once | Retried for up to 1 h; failures shown on the dashboard |
| Approval expiry sweeper | Periodic job (every 10 s) | — | An approval past `expires_at` is also refused at execute time, so a late sweep is safe |
| Long executions (> 30 s) | API returns `202 executing`; the gateway finishes and records the result; the SDK long-polls | — | Gateway timeouts per action |
| Metrics aggregation (dashboard cards) | Incremental counters in Redis + periodic rollups | — | Cards stale, nothing else |
| Audit chain verification | Scheduled job (daily) + on demand | — | Alert |
| Cost ingestion (beta) | `POST /v1/usage` writes a row; aggregation is async | — | Cost views stale; budget checks use the last known totals |
| Anomaly detection, scheduled reports (beta) | Workers over the action table | — | No effect on decisions |
| SIEM export (beta) | Outbox consumer | At least once | Retry and backlog alert |

## Why a transactional outbox

Publishing to Redis directly after a database commit can lose events (crash between the commit and the publish) or announce changes that were rolled back. Writing the event in the same transaction and relaying it afterwards gives "exactly the committed changes, at least once". The relay is a small loop inside the API process for the MVP, using `SELECT … FOR UPDATE SKIP LOCKED` so several replicas can share it.

Schedule task 5.2.12 mentions Redis pub/sub. We use **Redis Streams** instead, because pub/sub drops messages when no subscriber is connected, and the dashboard and SDKs need to resume after reconnecting (`Last-Event-ID`). See `09-live-events.md`.

## Waiting for approvals (SDK side)

| SDK mode | How | Default |
|---|---|---|
| Blocking | `GET /v1/actions/{id}?wait_seconds=30` in a loop until a terminal or `approved` state, up to the approval TTL | Yes |
| Async | `await client.wait(action_id)`, same long-poll on asyncio | — |
| Callback | `on_decision=` callback; the SDK runs the long-poll in a background thread | — |
| Webhook (server-side agents) | Proposal includes `callback_url` (allow-listed per agent); the API POSTs a signed event | Beta |

Long-polling is chosen over WebSockets for agents because it works through proxies, needs no persistent connection per agent, and degrades simply.
