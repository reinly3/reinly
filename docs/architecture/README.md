# Architecture and Design (Phase 2)

Status: **DRAFT for M1 design review.** Nothing here is accepted until the team signs off on the design freeze (task 2.3.4).

The design uses the **proposed defaults** for the open questions in `docs/requirements/01-open-questions.md` (PR #2): OQ-01 positioning via the gateway, OQ-05 gateway + advisory modes, OQ-06 all five resource types, OQ-11 child permissions ⊆ parent, OQ-16 Python/FastAPI/PostgreSQL/Redis/React. If the team decides differently, the affected documents need updating before M1.

## Index

| Task | Deliverable |
|---|---|
| 2.1.1 High-level architecture | [01-system-architecture.md](01-system-architecture.md) |
| 2.1.2 Deployment topology (ADR) | [adr/0004-deployment-topology.md](adr/0004-deployment-topology.md) |
| 2.1.3 Request lifecycle, sequence diagrams | [02-request-lifecycle.md](02-request-lifecycle.md) |
| 2.1.4 Sync vs async paths | [03-sync-async-paths.md](03-sync-async-paths.md) |
| 2.1.5 No-bypass strategy | [adr/0005-no-bypass-gateway.md](adr/0005-no-bypass-gateway.md) |
| 2.1.6 Approval binding | [adr/0006-approval-binding.md](adr/0006-approval-binding.md) |
| 2.1.7 Failure modes, fail-closed | [04-failure-modes.md](04-failure-modes.md) |
| 2.1.8 Multi-agent identity model | [05-multi-agent-identity.md](05-multi-agent-identity.md) |
| 2.2.1 Database schema | [database/DATABASE_DESIGN.md](database/DATABASE_DESIGN.md), [database/schema.sql](database/schema.sql), [database/schema_checks.sql](database/schema_checks.sql) |
| 2.2.2 Canonical action schema | [06-canonical-action.md](06-canonical-action.md), [schemas/action.schema.json](schemas/action.schema.json), [examples](schemas/examples/), [scripts/canonical_hash.py](../../scripts/canonical_hash.py) |
| 2.2.3 Risk score model | [07-risk-model.md](07-risk-model.md), [risk/default-weights.yaml](risk/default-weights.yaml), [risk/worked-examples.yaml](risk/worked-examples.yaml) |
| 2.2.4 Policy language | [08-policy-language.md](08-policy-language.md), [adr/0007-policy-format.md](adr/0007-policy-format.md), [schemas/policy.schema.json](schemas/policy.schema.json), [policies/default-policy-pack.yaml](policies/default-policy-pack.yaml), [policies/policy-tests.yaml](policies/policy-tests.yaml) |
| 2.2.5 OpenAPI specification | [api/openapi.yaml](api/openapi.yaml) |
| 2.2.6 Live event contracts | [09-live-events.md](09-live-events.md), [schemas/events.schema.json](schemas/events.schema.json) |
| 2.2.7 Audit log integrity | [10-audit-integrity.md](10-audit-integrity.md) |
| 2.2.8 Error codes and SDK exceptions | [11-errors-and-exceptions.md](11-errors-and-exceptions.md) |
| 2.3.1 Wireframes | [../design/WIREFRAMES.md](../design/WIREFRAMES.md), [clickable prototype](../design/prototype/index.html) |
| 2.3.2 Design system | [../design/DESIGN_SYSTEM.md](../design/DESIGN_SYSTEM.md), [../design/tokens.css](../design/tokens.css) |
| 2.3.3 Prototype review | Human task: use the prototype and the questions in WIREFRAMES.md |
| 2.3.4 M1 sign-off | Human task |

### Phase 4: Authentication and agent registry

| Task | Deliverable |
|---|---|
| 4.2.10 Auth API documentation, 4.2.12 bootstrap procedure | [12-authentication.md](12-authentication.md) |
| 4.2.5 SSO/OIDC hooks (design only) | [13-sso-oidc.md](13-sso-oidc.md) |

### Phase 5: Action interception and audit logging

| Task | Deliverable |
|---|---|
| 5.1.x intake and lifecycle, 5.2.x audit log, export, verification, retention, live events | [14-actions-and-audit-log.md](14-actions-and-audit-log.md) |

### Phase 6: Policy engine and RBAC

| Task | Deliverable |
|---|---|
| 6.1.x roles, 6.2.x documents and versions, 6.3.x evaluation, simulation, lint | [15-policies-and-roles.md](15-policies-and-roles.md) |

## Machine-checked consistency

`python scripts/validate_design.py` runs in CI (`Repo checks` job), and `--db` runs in the `Design DB schema checks` job. It verifies that:

- the JSON Schemas are valid; valid and invalid example actions behave as documented;
- the golden hash vectors reproduce (normalisation + RFC 8785 + SHA-256);
- the default policy pack validates and **33 policy test cases** pass under a reference evaluator;
- **15 risk worked examples** reproduce from the default weights;
- the example events validate;
- the OpenAPI document's `$ref`s resolve, its operationIds are unique, every operation declares security, and every example validates against its schema;
- action types, statuses and status transitions agree across the JSON Schema, OpenAPI, SQL, events and the lifecycle diagram, and error and reason codes agree between OpenAPI and the error catalogue;
- the design tokens meet WCAG AA contrast and the prototype uses the same values;
- `schema.sql` applies to PostgreSQL 16 and `schema_checks.sql` passes (append-only audit log, transition guard, role privileges, single-use tokens).

## Decisions that need the team (collected from the documents)

1. **Approvals outside an agent's roles:** may an approver authorise a one-off action the agent's roles don't allow? The design says yes, flagged in the UI (08 §5).
2. **Asynchronous audit sealing:** rows become tamper-evident about 1 s after insert, in exchange for throughput (10 §4).
3. **`git_push` as a separate action type** (an addition to the schedule's list, 06 §2).
4. **SSE only**, no WebSockets (09 §1), and **Redis Streams** instead of pub/sub (03).
5. **Python for the gateway** in the MVP, with the option to rewrite it separately later (ADR-0004).
6. Column-level encryption of `canonical_action`: deferred (DATABASE_DESIGN §6).
