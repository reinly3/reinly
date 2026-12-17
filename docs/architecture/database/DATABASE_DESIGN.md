# 2.2.1 — Database Design

Status: DRAFT for design review (M1).

- DDL (PostgreSQL 16): [`schema.sql`](schema.sql)
- Behavioural checks: [`schema_checks.sql`](schema_checks.sql). The DDL is applied to a scratch database and these checks are run against it. They passed locally on PostgreSQL 16.15 while this design was written, and `scripts/validate_design.py --db` re-runs them.

## 1. Entity overview

```mermaid
erDiagram
    tenants ||--o{ users : has
    tenants ||--o{ agents : has
    users ||--o{ agents : owns
    agents ||--o{ agents : "parent of"
    agents ||--o{ agent_credentials : "API keys"
    agents ||--o{ agent_roles : has
    policy_documents ||--o{ agent_roles : "role doc"
    policy_documents ||--o{ policy_document_versions : versions
    tenants ||--o{ policy_set_versions : snapshots
    tenants ||--o{ risk_config_versions : versions
    tenants ||--o{ targets : registers
    tenants ||--o{ resource_labels : labels
    agents ||--o{ actions : proposes
    actions ||--o| decisions : "decided by"
    decisions }o--|| policy_set_versions : "evaluated under"
    decisions }o--|| risk_config_versions : "scored under"
    actions ||--o| approvals : "may need"
    approvals ||--o{ approval_decisions : votes
    users ||--o{ approval_decisions : casts
    actions ||--o{ execution_tokens : authorises
    actions ||--o| executions : result
    tenants ||--o{ kill_switch_state : "stop history"
    tenants ||--o{ audit_log : "hash chain"
    tenants ||--|| audit_chain_heads : "chain head"
    tenants ||--o{ audit_checkpoints : "signed anchors"
    tenants ||--o{ outbox_events : events
```

The `gateway` schema (`credentials`, `consumed_tokens`, `execution_journal`) is deliberately left off this diagram. Only the gateway role can access it.

## 2. Tables by component

| Component | Tables | Notes |
|---|---|---|
| Tenancy | `tenants` | One row in the MVP; `tenant_id` everywhere (NFR-22) |
| Auth (users) | `users`, `user_sessions` | argon2id passwords; refresh tokens stored as SHA-256 |
| Auth (agents) | `agents`, `agent_credentials` | Keys stored as HMAC-SHA-256 with a server-side pepper (keys are 256-bit random, so a slow hash isn't needed); lookup by `key_prefix` |
| Registry | `targets`, `resource_labels` | Names agents may reference + sensitivity/environment labels (inputs to policy and risk) |
| Policy & RBAC | `policy_documents`, `policy_document_versions`, `policy_set_versions`, `agent_roles` | Every change creates an immutable policy-set snapshot; decisions reference it |
| Risk | `risk_config_versions` | Versioned weights (`risk/default-weights.yaml` format) |
| Actions | `actions`, `action_status_transitions` | Status changes enforced by trigger; immutable fields protected |
| Decisions | `decisions` | Outcome, category, score, explanation, matched rules, versions, timing |
| Approvals | `approvals`, `approval_decisions` | Hash + nonce binding (ADR-0006); one vote per user |
| Execution | `execution_tokens`, `executions` | Token issue record (control plane); result (gateway or agent-reported) |
| Kill switch | `kill_switch_state` | History table; the latest row per (tenant, agent/global) is current; Redis holds the fast copy |
| Audit | `audit_log` (partitioned monthly), `audit_chain_heads`, `audit_checkpoints` | Append-only, hash-chained (10-audit-integrity.md) |
| Events | `outbox_events`, `webhooks` | Transactional outbox (03-sync-async-paths.md) |
| Cost (beta) | `model_pricing`, `llm_usage`, `agent_budgets` | Phase 15 |
| Gateway | `gateway.credentials`, `gateway.consumed_tokens`, `gateway.execution_journal` | Envelope-encrypted secrets; single-use tokens; result journal |

## 3. Integrity built into the database (defence in depth)

The application enforces all of these too. The database repeats them so that an application bug can't break them.

| Guarantee | Mechanism | Checked in |
|---|---|---|
| Illegal action transitions are refused (5.1.8) | `actions_guard` trigger + `action_status_transitions` table | schema_checks §2 |
| An action's identity, hash and payload can't change after insert | Same trigger | §2 |
| Terminal statuses always have `completed_at` | CHECK constraint | §2 |
| A `deny` is always PROHIBITED (except `GATEWAY_MODE_REQUIRED`) | CHECK on `decisions` | §3 |
| Audit rows can't be updated or deleted, only sealed once | `audit_guard` trigger (UPDATE/DELETE/TRUNCATE) | §4 |
| The application role can't modify audit rows or read gateway secrets | Grants: `reinly_app` has INSERT/SELECT on `audit_log`, nothing on `gateway.*` | §5 |
| Only the sealer can set chain columns, and nothing else | Column-level UPDATE grant to `reinly_sealer` | §5 |
| The gateway can't change action rows directly; tokens are single-use | Grants; `gateway.consumed_tokens` primary key | §5 |
| IDs have the right prefix and format | CHECK regex on every ID column | §1 fixtures |

## 4. Database roles

| Role | Used by | Can |
|---|---|---|
| `reinly_app` | Governance API | Read and write the control-plane tables; insert-only on audit; **no** gateway schema |
| `reinly_sealer` | Audit sealer job | Read audit rows; set `chain_index`, `prev_hash`, `hash`, `sealed_at`; write checkpoints |
| `reinly_gateway` | Execution Gateway | Read actions, tokens, approvals, kill switch, agents, targets; full use of the `gateway` schema |
| `reinly_readonly` | Auditor tooling, analytics, backups verification | Read the control-plane tables |
| Owner (migration user) | Alembic migrations, partition maintenance | DDL only; not used at runtime |

## 5. Volume and performance (NFR-21, R-14)

- `actions`, `decisions` and `audit_log` grow with every action. At 500 decisions/s peak, but more typically ~5M actions/month for a busy install, `audit_log` gets ~3 rows per action.
- `audit_log` is **partitioned by month** from day one. Retention drops whole old partitions after writing a retention checkpoint (10-audit-integrity.md §5).
- `actions` and `decisions` aren't partitioned in the MVP (simpler foreign keys). Indexes cover the dashboard's main queries: by tenant + time, by agent + time, open actions, by session. Revisit partitioning at the 18.8 performance review if they exceed ~50M rows.
- Hot-path writes per auto-allowed action: three short transactions (02-request-lifecycle §1), each with 2–3 inserts/updates.
- JSONB columns (`canonical_action`, `risk_explanation`, `matched_rules`, `result`) aren't indexed by default. Add GIN indexes only for proven query needs.

## 6. Open points for review

1. `kill_switch_state` as a history table (latest row wins) vs a current-state table plus a history table. The history approach is simpler and auditable; it's a slight cost on reads, but the hot path reads Redis.
2. Global vs per-tenant audit chain. Per-tenant is designed in, so tenant exports are self-contained.
3. Whether `canonical_action` should be encrypted at rest at the column level (it can contain file contents). Proposal: rely on disk encryption for the MVP, and revisit with multi-tenancy (18.13).
