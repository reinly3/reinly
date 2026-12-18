# 15 — Policies, roles and RBAC in practice (Phase 6)

Status: implemented in Phase 6 (tasks 6.1.x, 6.2.x, 6.3.x). Design: [08-policy-language.md](08-policy-language.md), [ADR-0007](adr/0007-policy-format.md). Contract: [api/openapi.yaml](api/openapi.yaml), tag `policies`, plus `PUT /v1/agents/{id}/roles`.

> The ADR is still *Proposed* pending OQ-01. Phase 6 follows the proposed default (own YAML engine). If the team decides otherwise, the resource-string and verb model carry over.

## 1. What a new tenant gets

Every new tenant (and the existing default tenant, via the seed) starts with the **default policy pack** (`policies/default-policy-pack.yaml`): roles `read-only`, `developer`, `ops`, `restricted`, and the policies `baseline-prohibited`, `baseline-approvals`, `baseline-advisory-limits`. It is policy set version 1.

## 2. Giving agents roles

```bash
curl -X POST /v1/agents -d '{"name": "coder", "roles": ["developer"]}' ...
curl -X PUT /v1/agents/agt_…/roles -d '{"roles": ["developer", "ops"]}' ...
```

Unknown roles are refused (422). For a child agent, the response warns about roles its parent doesn't hold: a child never does more than its parent. Role changes are audited (`agent.roles_changed`).

## 3. Writing and changing policies

| Call | Roles | What it does |
|---|---|---|
| `GET /v1/policies[?kind=Role]` | all | Documents in the current set |
| `POST /v1/policies` `{source_yaml, change_note}` | SuperAdmin | Create one document → new set version |
| `PUT /v1/policies/{id}` + `If-Match: <version>` | SuperAdmin | New version; a stale `If-Match` is `409` |
| `DELETE /v1/policies/{id}` | SuperAdmin | Soft delete; a role assigned to agents is `409` |
| `GET /v1/policies/{id}/versions`, `POST …/rollback` | all / SuperAdmin | History; rollback = a new version with old content |
| `POST /v1/policies/validate` | SuperAdmin, Approver | Schema + lint, nothing saved |
| `POST /v1/policies/simulate` | SuperAdmin, Approver | Evaluate a sample action for an agent, against the current set or a draft |
| `GET /v1/policies/export[?version=N]`, `POST /v1/policies/import` (`merge`/`replace`) | SuperAdmin+Auditor / SuperAdmin | Multi-document YAML; import is all-or-nothing |

Every change creates an immutable **policy set version** (the tenant points at its current one), writes `policy.changed` to the audit log (who, which documents, versions, note) and announces it as a live event.

A change is refused (`422 POLICY_INVALID`) for schema errors, regexes outside RE2 (lookaround, backreferences, possessive), unknown roles in a scope, duplicate names or rule IDs, or YAML anchors/aliases. Lint warnings don't block: `SHADOWED_RULE`, `UNUSED_VERB`, `EMPTY_SCOPE`, `BROAD_ALLOW`, `DRY_RUN_ACTIVE`.

## 4. How evaluation works

Exactly 08-policy-language.md §5: deny overrides everything, then approval (strictest options merged), then role permission or an allow rule, else **default deny** (`NO_PERMISSION`). Extras implemented here:

* **Teams:** a child is checked against its parent and grandparent too; `scope.teams` matches the root and all descendants.
* **Delegation chain:** the action is also evaluated for every agent in `context.delegation_chain`; the strictest outcome wins, so the chain can only remove permissions.
* **Resource labels:** `environments` and `sensitivity` come from the `targets` registry and `resource_labels` patterns (highest priority wins). Unregistered: no environment, sensitivity `internal`. There's no API for labels yet (the gateway registry, Phase 10, and the dashboard will add one).
* **Performance:** compiled sets are cached per set version; rules are indexed by action type; a unit test keeps p95 under 10 ms (NFR-02).
* **Regexes** use RE2 (`google-re2`); if the wheel isn't available, Python `re` runs only RE2-compatible patterns.

## 5. Not wired into proposals yet

`POST /v1/actions` still blocks everything with `GOVERNANCE_ERROR`: a decision needs the risk score too (Phase 7), and the decision engine (Phase 8) combines both and records decisions. Until then, use **simulate** to see what a policy would do. Its `decision.category` is the **policy floor** (deny → PROHIBITED, flagged approval → HIGH, approval → MEDIUM, allow → LOW), `risk_score` is 0 and `risk_explanation.available` is `false`.

## 6. Open points for the team

* 08 §5 open question: may an approval grant beyond an agent's roles? Implemented as the design's default (yes, marked `outside_agent_roles`).
* OQ-01 / ADR-0007 still need a decision.
