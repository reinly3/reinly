# 2.2.4 — Policy Language and RBAC

Status: DRAFT for design review (M1). Decision record: [ADR-0007](adr/0007-policy-format.md).

- JSON Schema: [`schemas/policy.schema.json`](schemas/policy.schema.json)
- Default policy pack, validated in CI: [`policies/default-policy-pack.yaml`](policies/default-policy-pack.yaml)

## 1. Two building blocks

| Block | Answers | Example |
|---|---|---|
| **Role** (RBAC) | "What is this agent *generally* allowed to do?" Verbs on resources. | `developer` can `read, write, modify` on `file:workspace:**` |
| **Policy** | "What special rules apply?" Denials, approval requirements, exceptions, scoped to agents/roles/teams. | `deny-force-push-protected`, `approve-production` |

Agents get roles (`agent_roles`). Policies apply globally or to a scope.

## 2. Resource strings

Every action maps to one **resource string**, and roles and policies match against it with globs:

| Action target | Resource string | Example |
|---|---|---|
| file | `file:<root>:<path>` | `file:workspace:src/app.py` |
| terminal | `terminal:<sandbox>` | `terminal:default` |
| database | `database:<connection>` | `database:app_db` |
| http | `http:<scheme>://<host>[:port]<path>` (no query) | `http:https://api.example.com/v1/tickets` |
| git | `git:<repo>:<branch>` | `git:reinly:main` |
| other | `other:<resource>` | `other:mcp://slack/post_message` |

Glob rules: `*` matches within one segment (it does not cross `/`, and in the `file:<root>` part it matches any root); `**` matches across segments; matching is case-sensitive except for URL scheme and host, which are already lower-cased. A bare `**` matches every resource.

## 3. Verbs (RBAC)

| Verb | Action types |
|---|---|
| `read` | `file_read`, `db_query`, `api_call` with GET/HEAD/OPTIONS |
| `write` | `file_write`, `db_write`, `api_call` with POST/PUT/PATCH/DELETE, `git_commit` |
| `modify` | `file_modify` |
| `delete` | `file_delete` |
| `execute` | `terminal_exec`, `git_push`, `other` |

## 4. Policy document

```yaml
apiVersion: reinly.dev/v1
kind: Policy
metadata:
  name: deny-prod-db-writes
  description: No agent writes to the production database.
spec:
  priority: 800              # 0–10000, default 100. Orders explanations and lint; does NOT override effect precedence.
  enforcement: enforce       # or dry_run: evaluated and logged as "would have …", not applied
  scope:                     # omit for global
    roles: [developer]
    agents: [agt_01J…]
    teams: [agt_01J…]        # a root agent and all its descendants
  rules:
    - id: no-prod-writes
      effect: deny           # allow | deny | require_approval
      actions: [db_write]    # types, or "*", "file_*", "db_*", "git_*"
      match:                 # all present keys must match; items within a key are OR-ed
        resources: ["database:prod_*"]
      message: Production writes go through the migration pipeline, not agents.
```

### Match keys

| Key | Matches against | Notes |
|---|---|---|
| `resources` / `exclude_resources` | The resource string | An action matches if any `resources` pattern matches and no `exclude_resources` pattern matches |
| `commands` | Command text: the `shell` string, or `argv` joined with spaces | **RE2** regex (linear time, no ReDoS), searched (not anchored) |
| `sql` | SQL text | RE2 regex |
| `sql_statements` | Statement kinds from the SQL parser | Any statement in a multi-statement string counts |
| `methods` | HTTP method | |
| `parameters` | Exact values of top-level parameters | e.g. `{force: true}`, `{recursive: true}` |
| `environments`, `sensitivity` | Labels of the matched registered resource (`resources` table) | Unregistered resources: environment unknown (never matches), sensitivity `internal` |
| `enforcement_modes` | The agent's mode | e.g. stricter rules for advisory agents |

Policies match only on the **action and the agent**, never on the risk score. That lets policy and risk run concurrently (02-request-lifecycle §5), and keeps policies predictable. "Approve when risky" is what the risk categories already do.

### Approval options (only for `require_approval`)

| Field | Default | Meaning |
|---|---|---|
| `flagged` | false | Treat as HIGH: flagged UI, typed confirmation (ADR-0006) |
| `min_approvers` | 1 | 2 or 3 for four-eyes approval |
| `ttl_minutes` | 30 | Approval expiry |
| `forbid_owner_approval` | false | The agent's owner can't approve (no self-approval) |

When several approval rules match, the strictest value of each field wins (any `flagged`, max `min_approvers`, min `ttl_minutes`, any `forbid_owner_approval`).

## 5. Evaluation algorithm

```
input: normalised action A, agent G (roles, team, mode), tenant policy set P (one version)

applicable = policies in P where scope is empty or matches G (agent id, any role, team root)
matches    = rules r in applicable where A.type ∈ r.actions and r.match matches A
enforced   = matches whose policy.enforcement = enforce        (dry_run matches are only recorded)

if any r in enforced with effect = deny          → DENY   (PROHIBITED, reason POLICY_DENIED)
if any r in enforced with effect = require_approval
                                                  → APPROVAL (merged approval options)
permitted = role_permits(G, verb(A), resource(A)) or any r in enforced with effect = allow
if not permitted                                 → DENY   (PROHIBITED, reason NO_PERMISSION)  # default deny
otherwise                                        → ALLOW  (risk decides LOW / MEDIUM / HIGH)
```

- **Deny overrides** everything (6.3.2). A `require_approval` cannot be bypassed by an `allow`.
- **Default deny:** with no role permission and no allow rule, the answer is no.
- A `require_approval` match does **not** need a role permission. An approver can authorise one-off actions outside an agent's roles. This is deliberate and visible in the approval UI ("outside agent's roles").
  **Open question for review:** if the team prefers "approval can't grant beyond roles", change this line to also require `permitted`.
- `effective_permissions` for child agents is the intersection with the parent's (05-multi-agent-identity §2), and the delegation chain intersects further.
- The result records **every** matched rule (enforced and dry-run) with policy name, version and rule ID for the explanation and the audit log (US-LOG-02).

## 6. Versioning, validation, simulation

- A tenant has one **policy set**. Every change to any policy or role creates a new **policy set version** (immutable). Decisions store the version they used, so any decision can be replayed (NFR-12).
- `POST /v1/policies/validate` runs schema validation plus lint (6.2.3):
  - unknown action types, invalid globs, regexes that aren't valid RE2;
  - **shadowed rules:** an `allow` or `require_approval` whose matches are fully covered by a `deny` in an applicable policy (it can never take effect);
  - roles granting verbs that no action type uses on that resource kind (e.g. `execute` on `database:*`);
  - rules with an empty effective scope (agent IDs that don't exist).
- `POST /v1/policies/simulate` evaluates a sample action against the current set or a draft set, and returns the full decision (policy + risk) without logging an action (6.3.5, US-POL-05).
- Rollback = create a new version with the content of an old one (6.2.2, 13.6.5).

## 7. Performance (NFR-02: p95 < 10 ms)

- The compiled policy set (globs → precompiled matchers, regexes → RE2 objects) is cached per tenant and version, and invalidated by a version bump (6.3.4).
- Rules are indexed by action type, so evaluation only looks at rules for that type and `*`.
- Regex count per rule is capped at 100 (schema), and RE2 guarantees linear time.

## 8. Mapping to Cedar / OPA later (OQ-01, 20.5)

The model maps directly to Cedar: principal = agent (with roles and teams as parents), action = action type, resource = resource string, `deny` = `forbid`, `allow` = `permit`, conditions = `when` clauses. `require_approval` has no Cedar equivalent and would become an annotation. Export is planned after v1.0; the format avoids features that Cedar can't express (no arbitrary code, no score-based conditions).
