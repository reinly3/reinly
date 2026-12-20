# 17. Decision engine (Phase 8)

How the decision table in `02-request-lifecycle.md` §2 is implemented. Code: `backend/src/reinly_server/decision/`.

## 1. Flow

`POST /v1/actions` → validate → log (committed) → kill check → **`DecisionEngine.evaluate`** → decision stored → action moves to `approved`, `pending_approval` or `blocked`.

`DecisionEngine` is the default evaluator. The container can still hold a replacement, which tests use to force a particular outcome. It:

1. Re-reads the agent.
2. Evaluates the tenant's current policy set (Phase 6) and looks up the set version used.
3. Gets the current risk configuration version, storing the default as version 1 if the tenant has never changed it. Decisions must reference a stored version.
4. Scores risk (Phase 7) with the target's sensitivity and environment. This happens **even when the policy denies**, so the explanation is complete.
5. Applies the pure function `decision.table.decide()`.

## 2. The table (`decide`)

| Row | Condition | Outcome | Category | Reason |
|---|---|---|---|---|
| 1 | Agent not active | deny | PROHIBITED | `AGENT_SUSPENDED` |
| 2–3 | Policy deny, prohibited pattern or no permission | deny | PROHIBITED | the policy's reason code |
| 4 | Error, timeout or unknown input | deny | PROHIBITED | `GOVERNANCE_ERROR` |
| 5 | Advisory and the category is above the agent's `max_advisory_category` | deny | as computed | `GATEWAY_MODE_REQUIRED` |
| 6 | Flagged approval rule, or the combined category is HIGH | require_flagged_approval | HIGH | — |
| 7 | Approval rule, or MEDIUM | require_approval | MEDIUM | — |
| 8 | Otherwise | allow | LOW | — |

The combined category is the stricter of the policy's category and the risk category. A score can't undo a policy deny, and risk on its own never produces PROHIBITED.

Engine errors (row 4) aren't returned by `decide`. They are raised, and the action service blocks the action with `GOVERNANCE_ERROR` and writes `action.evaluation_failed`. `decide` itself returns a `GOVERNANCE_ERROR` deny for any input it doesn't recognise: an unknown effect, category or mode.

## 3. What is stored

- One row in `decisions` per evaluated action (migration `0007`): outcome, category, score, reason code, risk explanation (with `permission`), matched rules, policy set version, risk config version, `evaluation_ms`. The row is immutable, and `action_id` is unique.
- The `action.decided` audit entry carries the same data, plus `decision_id`, the merged **approval options** (`flagged`, `min_approvers`, `ttl_minutes`, `forbid_owner_approval`) and `outside_agent_roles`. Phase 9 uses these.
- A decision from a plugged-in evaluator without versions (tests) is recorded in the audit log only.
- When evaluation fails there is no decision row; the audit entry records the error.

`GET /v1/actions/{id}` and the admin views read the decision row (falling back to the audit entry for older actions). The admin list's `category` filter now works.

## 4. Response to the SDK (8.6)

The response is unchanged: `ActionStatus` with `decision` = `{outcome, category, risk_score, reason_code, message, matched_rules}`. A blocked action is `200` with `status: blocked`. The status is `202` when it's `pending_approval`, which stays pending until Phase 9 adds approvals.

## 5. Tests

- `tests/unit/test_decision_engine.py`: all 216 combinations of agent state × policy result × risk category × mode × advisory limit against a separately written oracle (8.7), plus 20,000 fuzzed inputs, including garbage values, checking the invariants (8.8). The invariants: deny ⇔ PROHIBITED (apart from the advisory case), a policy deny always wins, unknown input never allows, and the result is never below what policy or risk asked for.
- `tests/integration/test_decisions.py`: propose → decision end to end (8.9). Covers allow, policy deny, no permission, MEDIUM/HIGH from risk, the advisory limit, the category filter, and engine failure.

## 6. Not yet

- The global kill switch arrives in Phase 11, so row 1 only checks the agent's own status.
- Approvals for `pending_approval` actions arrive in Phase 9, and execution in Phase 10.
