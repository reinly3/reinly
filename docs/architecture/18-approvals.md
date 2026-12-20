# 18. Approvals (Phase 9)

How ADR-0006 (approval binding) and the approval parts of `02-request-lifecycle.md` are implemented. Code: `backend/src/reinly_server/approvals/`.

## 1. Lifecycle

```
decision MEDIUM/HIGH ──> pending ──approve(s)──> approved ──use──> consumed
                            │                       │
                            ├─reject──> rejected    ├─TTL passed──> expired (action rejected)
                            ├─TTL passed──> expired ├─agent cancels──> cancelled
                            ├─agent suspended──> rejected
                            └─agent cancels──> cancelled
```

- **Creation (9.2, 9.3).** When the decision engine (Phase 8) decides `require_approval` or `require_flagged_approval`, the approval is written in the same transaction as the decision. It carries:
  - the stored action's hash and a random 128-bit nonce;
  - `flagged` and `required_approvals` (1–3, from the policy's `min_approvers`);
  - `forbid_owner_approval`, which is always on when flagged;
  - `outside_agent_roles`;
  - the expiry (policy `ttl_minutes`, default 30).

  It is audited as `approval.requested` and published as a live event.
- **Voting (9.6–9.8, 9.11).**
  - Only `approver` and `superadmin` can vote. Anyone else gets 403.
  - Each user votes once. A second vote, or a vote on an approval that isn't pending, gets `409 APPROVAL_ALREADY_DECIDED`.
  - The agent's owner can't vote when `forbid_owner_approval` is set: `403 APPROVAL_SELF_FORBIDDEN`.
  - Approving a flagged approval needs the confirmation phrase, the first 8 hex characters of the action hash. Without it: `422 APPROVAL_CONFIRMATION_MISMATCH`.
  - One reject rejects the action (`APPROVAL_REJECTED`, with the reason).
  - When enough approvals arrive, the stored action's hash and the agent's status are checked again, and the action moves to `approved`.
  - Every vote is stored in `approval_decisions` and audited (`approval.decided`). The live event also goes to the agent's control stream.
- **Using it (9.10).** `ApprovalService.consume()` runs before anything executes. It requires:
  - the status is `approved` and the approval hasn't expired;
  - the agent is active;
  - the recomputed hash of the stored payload equals both the action's and the approval's hash.

  It then moves the approval `approved → consumed` with a conditional update, so it can only be used once. Any failure refuses and records `approval.use_refused`.
  - Advisory actions consume their approval when the agent reports its result.
  - Gateway actions consume it when execution starts (Phase 10). Until then `POST /v1/actions/{id}/execute` checks everything and answers `503 GOVERNANCE_UNAVAILABLE` *without* consuming the approval.
- **Expiry (9.4).** The approval sweeper is a background loop that runs every 5 s, using `SKIP LOCKED` so replicas don't collide. It:
  - expires pending and approved-but-unused approvals past their TTL, and rejects the action with `APPROVAL_EXPIRED`;
  - rejects pending approvals of agents that are no longer active (`AGENT_SUSPENDED`).

  Listing approvals and voting also expire anything overdue first.

## 2. API

| Endpoint | Roles | Notes |
|---|---|---|
| `GET /v1/approvals` | all admin roles | Filters: `status` (default `pending`), `flagged`, `agent_id`; cursor pagination |
| `GET /v1/approvals/{id}` | all admin roles | Includes the stored canonical payload, hash, confirmation hint, decision and risk explanation, the agent's context (untrusted, shown separately), the votes, and `you_can_decide` |
| `POST /v1/approvals/{id}/approve` | superadmin, approver | `{reason, confirmation?}` |
| `POST /v1/approvals/{id}/reject` | superadmin, approver | `{reason}` |
| `POST /v1/actions/{id}/execute` | the agent | Gateway mode. Phase 9: checks only, then 503 (see above) |

Agents see an `approval` summary in `ActionStatus` (status, flagged, required approvals, approvals received, expiry, and the rejection reason). They wait with the existing long-poll (`GET /v1/actions/{id}?wait_seconds=30`), which returns as soon as the status changes (9.9).

## 3. Notifications (9.12, 9.13)

- **Dashboard:** `approval.requested`, `approval.decided` and `approval.expired` live events on the tenant feed.
- **Webhook** (MVP channel, US-APR-06): set `REINLY_APPROVAL_WEBHOOK_URL` (https outside local) and `REINLY_APPROVAL_WEBHOOK_SECRET`.
  - Each new approval is POSTed once, as JSON with identifiers, the resource, the category, flagged and expiry, plus a dashboard link (`REINLY_DASHBOARD_URL`). The **parameters are never included**.
  - Headers: `X-Reinly-Event`, `X-Reinly-Timestamp`, and `X-Reinly-Signature: sha256=HMAC(secret, "<timestamp>.<body>")`.
  - Delivery is at-least-once, de-duplicated with a Redis mark and retried on failure. A failing webhook never changes an approval.
- Email and Slack are Beta (`04-mvp-scope.md`).

## 4. Open decision: approvals beyond the agent's roles (08 §5)

Until the team decides, an approval for an action outside the agent's roles is **allowed but always flagged**. The approver must confirm, the owner can't approve it, and the detail view shows `outside_agent_roles: true`. If the decision goes the other way, change `create_approval` and the policy engine.

## 5. Tests

`tests/integration/test_approvals.py` covers:
- creation and binding;
- approve and reject;
- double votes and wrong roles;
- flagged confirmation and owner rules;
- two approvers;
- expiry, suspension and cancel;
- single use;
- a payload changed after approval (the immutability trigger refuses first; going around it as a superuser is still caught by the hash check);
- another agent trying to use the approval;
- execute without a gateway;
- advisory consumption;
- the webhook's signature and contents.

`tests/unit/test_approvals_unit.py` covers the helpers.
