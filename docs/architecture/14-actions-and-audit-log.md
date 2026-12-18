# 14 — Action intake and the audit log (Phase 5)

Status: implemented in Phase 5 (tasks 5.1.x and 5.2.x). This is the usage and operations guide. The designs are [06-canonical-action.md](06-canonical-action.md), [02-request-lifecycle.md](02-request-lifecycle.md), [09-live-events.md](09-live-events.md) and [10-audit-integrity.md](10-audit-integrity.md); the contract is [api/openapi.yaml](api/openapi.yaml), tags `actions` and `audit`.

## 1. Proposing an action (agents)

```bash
curl -s -X POST http://127.0.0.1:8000/v1/actions \
  -H "Authorization: Bearer $AGENT_TOKEN" -H "Content-Type: application/json" \
  -d '{"action": {"schema_version": "1.0", "type": "file_read",
                  "target": {"kind": "file", "root": "workspace", "path": "src/app.py"},
                  "parameters": {}},
       "enforcement": "gateway", "idempotency_key": "run-42-step-7"}'
```

What happens, in order:

| Step | Result on failure |
|---|---|
| Authenticate the agent token | `401` |
| Validate against `action.schema.json`, normalise the target, fill defaults, hash (06 §3-4) | `422 VALIDATION_ERROR` with JSON pointers, or `413 ACTION_TOO_LARGE` over 1 MiB. **Nothing is stored.** |
| Idempotency: same key + same action → the existing action is returned; same key + different action | `409 IDEMPOTENCY_CONFLICT` (with the original `action_id`) |
| **Log the proposal** (action `proposed` + audit entry + live event) and **commit** | `503 GOVERNANCE_UNAVAILABLE` if the database fails |
| Kill check: is the agent still active? | action `blocked` (`AGENT_SUSPENDED`), `403` with the `action_id` |
| Evaluate (policy, risk, decision) within `REINLY_EVALUATION_TIMEOUT_MS` (2 s) | action `blocked` (`GOVERNANCE_ERROR`) |
| Record the decision (audit + event) and move to `approved`, `pending_approval` or `blocked` | — |

> **Until the decision engine exists (Phase 8), every action ends `blocked` with `GOVERNANCE_ERROR`.** That is the fail-closed behaviour from 04-failure-modes.md, not a bug: nothing is allowed without an evaluation. The evaluator is pluggable (`actions/evaluation.py`); Phases 6-8 provide the real one.

Responses are `ActionStatus`. `200` means final or decided; `202` means waiting for someone else (`pending_approval`, `executing`).

Other agent calls:

| Call | Purpose |
|---|---|
| `GET /v1/actions/{id}?wait_seconds=30` | Status of the agent's own action; long-polls until the status changes or the time is up. Other agents' actions are `404`. |
| `POST /v1/actions/{id}/result` | **Advisory mode only.** Report what the agent did with an `approved` action: `succeeded`, `failed`, `timeout` (→ `failed`, `EXECUTION_TIMEOUT`) or `cancelled`. Stored in `executions`; free text is redacted and cut to 512 characters. |
| `POST /v1/actions/{id}/cancel` | Cancel a `pending_approval` or `approved` action (`CANCELLED_BY_AGENT`). Final actions are returned unchanged. |

`POST /v1/actions/{id}/execute` (gateway mode) comes with the gateway in Phase 10.

## 2. Lifecycle

Ten states and fourteen legal transitions (02-request-lifecycle.md). The service checks them (`actions/lifecycle.py`) and the database enforces the same table with a trigger, so even a direct SQL update can't make `blocked → approved` or change an action's hash. A unit test keeps the two tables identical.

## 3. Dashboard views

| Call | Roles | Notes |
|---|---|---|
| `GET /v1/actions` | all | Newest first. Filters: `agent_id`, `status`, `type`, `category` (comma lists), `session_id`, `from`, `to`, `q` (resource search). `category` matches nothing until decisions exist (Phase 8). |
| `GET /v1/actions/{id}` with an admin token | all | `ActionDetail`: canonical action (unredacted, needed to execute and re-hash it), untrusted context, decision, result and the timeline from the audit log. |

## 4. The audit log

### What is recorded

Every state change writes an audit entry **in the same transaction** as the change: `action.proposed`, `action.status_changed`, `action.evaluation_failed`, `action.decided` (outcome, category, score, matched rules), `action.executed`, plus the Phase 4 registry and auth events, and `audit.exported`, `audit.verified`, `audit.retention_truncated`. Payloads are redacted (`core/redaction.py`); action parameters appear only in summarised, redacted form.

### Hash chain and checkpoints

The **sealer** runs inside the API every 500 ms (`REINLY_AUDIT_SEAL_INTERVAL_MS`). It chains new rows per tenant (`hash = SHA-256(prev_hash || JCS(entry))`, 10 §3) and writes a signed checkpoint every hour (`REINLY_AUDIT_CHECKPOINT_INTERVAL_S`). Several API replicas can run it: a PostgreSQL advisory lock gives each tenant one sealer at a time.

The checkpoint key is derived from `REINLY_SECRET_KEY` (label `audit-checkpoint-ed25519`), separate from the token keys. Rotating the secret means older checkpoints no longer verify with the new key; keep the old secret to verify history, or re-anchor with a new checkpoint (to be designed with key rotation, Phase 18).

### Verification

```bash
python -m reinly_server.audit.cli verify --tenant default     # exit code 0 = passed
```

or `POST /v1/audit/verify` (SuperAdmin, Auditor), then poll `GET /v1/audit/verify/{job_id}`. Checks: chain, head, checkpoints, freshness (nothing unsealed for over 5 minutes) and completeness (every action has its `action.proposed` entry). The result is itself audited.

### Query and export

* `GET /v1/audit?event_type=action.*&subject_id=…&actor_id=…&from=…&to=…` (SuperAdmin, Auditor), newest first.
* `GET /v1/audit/export?format=csv|jsonl&from=…&to=…`, at most 366 days per export, streamed. The export is audited. CSV cells that start with `=`, `+`, `-` or `@` are prefixed with `'` so spreadsheets don't run them as formulas.

### Partitions and retention (5.2.10)

`audit_log` is partitioned by month. The migration and a background job keep `REINLY_AUDIT_PARTITIONS_AHEAD` (3) months ready. Rows from before the first monthly partition live in the default partition.

Retention is `REINLY_AUDIT_RETENTION_DAYS` (365, NFR-20). Old partitions are **not** removed automatically; an operator runs, as the database owner:

```bash
python -m reinly_server.audit.cli retention            # list expired partitions
python -m reinly_server.audit.cli retention --apply    # record, checkpoint, then drop them
```

## 5. Live events (5.2.12)

State changes also write to `outbox_events` in the same transaction. The **relay** (in the API, every 200 ms) publishes committed events to Redis Streams `tenant:{id}:feed` and, for the events an agent needs, `agent:{id}:control` (09 §2). Delivery is at least once and ordered per stream. The schedule said "Redis pub/sub"; the design (09) chose Streams because pub/sub loses events when nobody is listening and can't resume.

Events carry IDs, types, resource strings and outcomes only, never parameters, commands, SQL or agent reasoning. The SSE endpoints that read the streams come with the dashboard (Phase 13) and the SDK control channel (Phase 11).

## 6. Known limits

* No `decisions` table yet: it references policy and risk configuration versions (Phases 6-7). Decisions are recorded in the audit log, and `GET` responses read them back from there. Phase 8 adds the table.
* Long-polling (`wait_seconds`) keeps one database connection per waiting request. Fine for the MVP; a Redis-notified wait can replace it if many agents poll at once.
* The 1 MiB limit is checked after the request body is parsed. A reverse-proxy body limit (e.g. Caddy `request_body max_size 2MB`) should stop larger uploads earlier.
* The verification job's state lives in Redis for 24 hours; a job that was running when the API restarted stays `running` until it expires.
