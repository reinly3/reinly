# ADR-0006: Approval binding (canonical payload hash, nonce, expiry)

- **Status:** Proposed
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at M1 design review
- **Schedule task / related:** 2.1.6, 2.2.2, 9.3, 9.10, 9.15, 9.16, US-APR-04, T-10, T-11, T-12, SM-04

## Context

An approval must authorise **exactly one action, exactly as shown to the approver, exactly once**. Without binding, an agent could get approval for `rm build/tmp.txt` and then run `rm -rf /`, or replay one approval many times.

## Decision

### 1. Canonical action and hash

- The **hashed payload** is the subset of the canonical action that determines what executes:
  `{"schema_version", "tenant_id", "agent_id", "type", "target", "parameters"}`.
  `context` (framework, tool name, reasoning text, …) is **not** hashed. It never affects execution.
- `tenant_id` and `agent_id` come from the **authenticated identity**, never from the request body.
- Targets are **normalised before hashing** (see `06-canonical-action.md`): absolute canonical paths, lower-case URL scheme and host, default ports removed, argv form for commands, and so on.
- Canonical JSON: **RFC 8785 JSON Canonicalization Scheme (JCS)**. Sorted keys, no insignificant whitespace, standard number serialisation. Binary content (file bodies) is carried base64-encoded inside the JSON so it is covered by the hash.
- `action_hash = "sha256:" + hex(SHA-256(JCS(hashed_payload)))`.

### 2. Approval record

Created when the decision is `require_approval` or `require_flagged_approval`:

| Field | Purpose |
|---|---|
| `approval_id` | UUID |
| `action_id`, `action_hash` | The exact action |
| `nonce` | 128 random bits, copied into the execution token as claim `apn`. The gateway checks it against the approval record, so a token can't be matched to a different approval for an identical payload. |
| `agent_id`, `tenant_id` | Who asked |
| `policy_version_id`, `risk_config_version_id` | Under which rules it was evaluated |
| `flagged`, `required_approvals` | HIGH-risk handling (1 or 2 approvers) |
| `created_at`, `expires_at` | TTL, default 30 min (OQ-09), per-policy override |
| `status` | `pending` → `approved` / `rejected` / `expired` / `cancelled` → `consumed` |

The approver UI shows the **stored canonical payload** and its hash. It never shows an agent-provided summary in place of the payload (T-10).

### 3. Using an approval

1. When the agent asks to execute (or the SDK's waiter resumes), the control plane checks: status is `approved`, not expired, agent still active, no kill switch, and the **stored action's recomputed hash equals `action_hash`**.
2. It moves the approval `approved → consumed` with a conditional update (`WHERE status = 'approved'`), so a second use fails (T-11).
3. It issues the execution token (ADR-0005) with `ah = action_hash` and `apr = approval_id`. The gateway re-verifies the hash independently.
4. If the agent wants to change *anything* in the action, that is a **new action** with a new hash and a new decision.

### 4. Approver rules

- Only users with the Approver role (or SuperAdmin) can decide.
- No self-approval: the approver must not be the agent's owner when the policy sets `forbid_owner_approval: true` (default for flagged approvals).
- Flagged (HIGH) approvals: the approver must type the confirmation phrase shown (the first 8 hex characters of the action hash), and `required_approvals` may be 2. Each decision is recorded separately in `approval_decisions`.
- A decision on an approval that is no longer `pending` returns `409 APPROVAL_ALREADY_DECIDED`.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **JCS + SHA-256 over normalised payload (chosen)** | Standard, language-independent (the TypeScript SDK can compute the same hash), deterministic | Must normalise carefully. Normalisation bugs give false mismatches, which fail closed and are therefore safe. |
| Hash of raw request bytes | Trivial | Whitespace or key order changes break it; different SDKs disagree |
| No hash, approve by action ID only | Simple | The stored payload could be swapped in the DB or by a bug; no defence in depth |
| Sign the approval with the approver's key | Strong non-repudiation | Key management for every approver; overkill for MVP. Could be a later enhancement. |

## Consequences

- One shared canonicalisation and hashing module (`reinly_server.intake.canonical`) with golden test vectors in `docs/architecture/schemas/examples/`. The SDK uses the same vectors.
- Test cases (9.15, 9.16): payload changed after approval; replay of a consumed approval; expired approval; approval for agent A used by agent B; approval after agent suspended; approval decided twice.
