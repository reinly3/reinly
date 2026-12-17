# 2.2.7 — Audit Log Integrity

Status: DRAFT for design review (M1). Implements US-LOG-03, NFR-16 and SM-08; mitigates T-18.

## 1. What goes into the audit log

Every security-relevant event: action lifecycle changes (proposed, decided, status changes, execution results), approvals and votes, agent registration, key creation and revocation, status changes, policy and role changes, risk-config changes, kill-switch changes, logins and failed logins, admin user changes, exports, verification runs and retention truncations.

Each row records: `tenant_id`, `occurred_at`, `event_type`, `actor_type`/`actor_id` (agent, user or system), `subject_type`/`subject_id`, `request_id` and `data`. `data` is **redacted** (5.2.6): secrets are never stored, and action parameters appear only in redacted form. The full canonical action stays in `actions.canonical_action` with restricted access.

## 2. Three layers of protection

| Layer | Protects against | How |
|---|---|---|
| **Append-only database rules** | Accidental or malicious UPDATE/DELETE/TRUNCATE through the application | `audit_guard` trigger; `reinly_app` has INSERT/SELECT only (schema.sql, verified by `schema_checks.sql`) |
| **Hash chain** | Edits by someone who bypasses the trigger (DB owner, restore from a doctored backup): changed, deleted or reordered rows | Each sealed row's hash covers its content and the previous row's hash |
| **Signed checkpoints, optionally exported** | Rewriting the *whole* chain from some point, or cutting off the tail | Hourly Ed25519-signed checkpoint of `(chain_index, hash)`; optional export to storage the database admin can't change (S3 Object Lock / SIEM) |

## 3. Hash chain specification

```
entry_i = {
  "tenant_id", "chain_index", "id", "occurred_at", "event_type",
  "actor_type", "actor_id", "subject_type", "subject_id", "request_id", "data"
}                                  # occurred_at as RFC 3339 UTC with microseconds, e.g. "2027-01-15T10:00:00.000000Z"

prev_hash_1 = 32 zero bytes
hash_i      = SHA-256( prev_hash_i || UTF-8( JCS(entry_i) ) )          # JCS = RFC 8785, as for actions
prev_hash_{i+1} = hash_i
```

`chain_index` is contiguous per tenant (1, 2, 3, …) and assigned at sealing time. It defines the order of the chain. Row `id` (identity) may have gaps from rolled-back transactions, and that's fine because the chain doesn't use it for ordering.

## 4. Sealing (why it's asynchronous)

Computing the chain inside every request would serialise all audit writes on one row lock (the chain head). At the target of 500 decisions/s × ~3 entries, that row would become the bottleneck. Instead:

1. Requests **insert** audit rows with `hash = NULL` as part of their transaction. Inserts don't block each other. The append-only trigger already protects unsealed rows from modification.
2. The **sealer** (a single active worker per tenant, chosen by a PostgreSQL advisory lock; it runs in the API process for the MVP) runs every 500 ms:
   ```sql
   BEGIN;
   SELECT … FROM audit_chain_heads WHERE tenant_id = $1 FOR UPDATE;
   SELECT … FROM audit_log WHERE tenant_id = $1 AND hash IS NULL ORDER BY id LIMIT 1000;
   -- compute chain_index, prev_hash, hash for each row in order
   UPDATE audit_log SET chain_index = …, prev_hash = …, hash = …, sealed_at = now() WHERE id = …;  -- allowed once by the trigger
   UPDATE audit_chain_heads SET last_index = …, last_hash = …, updated_at = now();
   COMMIT;
   ```
3. Typical time from insert to sealed: under 1 second. **Alert** if any row stays unsealed for more than 60 s (sealer down).

Trade-off: a row is tamper-*evident* only after sealing. Before that, it is still protected by the trigger and grants. This window was judged acceptable for the throughput gained; reviewers should confirm.

## 5. Checkpoints and retention

- **Hourly checkpoint:** the sealer writes `audit_checkpoints(chain_index, hash, key_id, signature)`, where the signature is Ed25519 over `"reinly-audit-checkpoint|{tenant}|{chain_index}|{hex(hash)}"`. The audit signing key is separate from the execution-token key.
- **Export (recommended for production, beta feature):** checkpoints are also written to an external, write-once location. Then even a database superuser can't rewrite history undetected.
- **Retention (5.2.10, OQ-19):** old monthly partitions are dropped by a maintenance job running as the owner role, never through the application. Before dropping, the job appends an audit event `audit.retention_truncated` with the last `chain_index` and `hash` of the removed range, and forces a checkpoint. Verification then starts from that checkpoint.

## 6. Verification tool (5.2.9)

`reinly audit verify [--from-index N] [--tenant T]`, also exposed as `POST /v1/audit/verify` (SuperAdmin or Auditor; runs as a background job). It reports:

1. **Chain:** walks rows by `chain_index`, recomputes each hash, and reports the **first** mismatch or gap.
2. **Head:** the last row matches `audit_chain_heads`.
3. **Checkpoints:** every signature is valid and every checkpoint matches the row at its index; exported checkpoints (when configured) match too.
4. **Freshness:** no unsealed rows older than 5 minutes.
5. **Completeness:** cross-checks other tables. Every action has an `action.proposed` entry, every decision an `action.decided` entry, every approval vote an entry (SM-01).

The result is itself written to the audit log (`audit.verified`) and shown on the dashboard. A daily scheduled run gives SM-08.

## 7. What this does not protect against

- A compromised Governance API that writes **false** events in the first place. The chain proves the log wasn't changed afterwards, not that every entry is true. The gateway's independent execution journal and the cross-checks in §6 reduce this risk.
- Loss of the whole database without backups (an availability issue; see NFR-10).
