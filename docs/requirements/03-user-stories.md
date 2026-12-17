# 1.1.3 — User Stories

Status: DRAFT.

User stories for the 8 core components (overview section 3), plus the SDK and dashboard that expose them. Each story has a priority and acceptance criteria (AC) that later become test cases.

**Priority:** `MVP` = needed for M4 · `Beta` = M5 · `v1` = M6 · `Later` = after v1.0.
**Personas:** P-1 Admin, P-2 Security Officer, P-3 Developer, P-4 Auditor, A-1 Agent.

---

## A. Authentication (AUTH)

**US-AUTH-01 — Register an agent** · MVP · P-1
As an admin, I want to register an agent with a name, framework, owner and description, so that every agent has a known identity.
- AC1: Registration returns a unique agent ID and an API key that is shown **once**.
- AC2: The API key is stored only as a hash.
- AC3: The registration appears in the audit log.

**US-AUTH-02 — Agent authenticates** · MVP · A-1
As an agent, I want to authenticate with my API key, so that my requests are attributed to me.
- AC1: Requests without a valid key get `401` and are logged.
- AC2: Requests from a suspended or deactivated agent get `403` with error code `AGENT_SUSPENDED`.
- AC3: The key can be exchanged for a short-lived token (≤ 15 min).

**US-AUTH-03 — Rotate and revoke keys** · MVP · P-1
As an admin, I want to rotate or revoke an agent's key, so that a leaked key can be made useless.
- AC1: After revocation, the old key fails within 5 seconds.
- AC2: Rotation can keep the old key valid for a configurable overlap period (default 0).

**US-AUTH-04 — Admin login** · MVP · P-1, P-2, P-4
As a dashboard user, I want to log in with my own account, so that my actions (approvals, policy edits) are attributed to me.
- AC1: Passwords are hashed with a modern algorithm (argon2 or bcrypt).
- AC2: Repeated failed logins are rate-limited and logged.
- AC3: Access tokens expire; refresh tokens can be revoked at logout.

**US-AUTH-05 — Parent and child agents** · MVP · P-1, P-3
As a developer of a multi-agent system, I want child agents linked to a parent, so that I can see and control a whole agent team.
- AC1: A child's permissions are a subset of its parent's (see OQ-11).
- AC2: Suspending a parent suspends its children.

**US-AUTH-06 — SSO login** · Beta · P-1
As an admin, I want dashboard login through our identity provider (OIDC), so that access follows our existing accounts.

---

## B. Action Logger (LOG)

**US-LOG-01 — Log every proposed action** · MVP · P-4
As an auditor, I want every proposed action recorded *before* it is evaluated, so that nothing an agent attempts is missing from the record.
- AC1: Each record has agent ID, action type, target, parameters (redacted), timestamp, correlation ID and status.
- AC2: An action that fails validation is still logged, with the reason.
- AC3: If the log write fails, the action is **not** evaluated or executed (fail closed).

**US-LOG-02 — Log decisions and results** · MVP · P-2, P-4
As a security officer, I want the decision, risk score, matched policies and execution result stored with each action, so that I can see why it was allowed or blocked.

**US-LOG-03 — Tamper-evident log** · MVP · P-4
As an auditor, I want the audit log to be append-only with a hash chain, so that I can prove it has not been altered.
- AC1: Updates and deletes on audit tables are rejected at the database level.
- AC2: A verification tool reports the first broken link, if any.

**US-LOG-04 — Redact secrets** · MVP · P-2
As a security officer, I want secrets and tokens in parameters redacted before storage, so that the audit log does not become a secrets store.
- AC1: Known patterns (API keys, bearer tokens, passwords in connection strings) are replaced with `[REDACTED]`.
- AC2: The hash used for approval binding is computed on the unredacted payload, but the unredacted payload is not stored.

**US-LOG-05 — Search and export** · MVP · P-4
As an auditor, I want to filter actions by agent, type, risk, status and date, and export them as CSV or JSON, so that I can produce evidence.

**US-LOG-06 — Retention** · Beta · P-1, P-4
As an admin, I want to configure how long logs are kept, so that we meet our retention policy.

---

## C. Risk Assessment Engine (RISK)

**US-RISK-01 — Score every action** · MVP · P-2
As a security officer, I want every action scored from 0 to 100 using weighted rules, so that the level of oversight matches the danger.
- AC1: Score uses action type, target, parameters, agent permissions, resource sensitivity and estimated impact.
- AC2: The same action with the same context always gets the same score (deterministic).

**US-RISK-02 — Classify into categories** · MVP · P-2
As a security officer, I want each score mapped to LOW, MEDIUM or HIGH by configurable thresholds, and policy denials always mapped to PROHIBITED, so that the outcome is predictable.
- AC1: A policy deny gives PROHIBITED even if the score is 0.
- AC2: Default thresholds: LOW 0–29, MEDIUM 30–69, HIGH 70–100 (to be calibrated in 7.2.8).

**US-RISK-03 — Explain the score** · MVP · P-2
As an approver, I want to see which rules fired and how much each contributed, so that I can judge whether the score is right.

**US-RISK-04 — Understand commands and queries** · MVP · P-2
As a security officer, I want shell commands and SQL analysed (for example `rm -rf`, `sudo`, pipes to shell, `DELETE` without `WHERE`, `DROP`), so that dangerous actions are caught even when phrased differently.
- AC1: A labelled test set of at least 200 sample actions reaches ≥ 95% correct category (see SM-05).

**US-RISK-05 — Tune weights** · MVP · P-1, P-2
As an admin, I want to adjust rule weights and thresholds through the API, so that we can reduce false alarms without code changes. Every change is audit-logged.

**US-RISK-06 — Rate-based risk** · MVP · P-2
As a security officer, I want an unusually high action rate from one agent to raise its risk (and an optional hard rate limit), so that a runaway loop of "harmless" actions is noticed.

---

## D. Policy Engine and RBAC (POL)

**US-POL-01 — Define policies** · MVP · P-1, P-2
As an admin, I want to write policies in YAML/JSON with conditions, an effect (`allow`, `deny`, `require_approval`), a priority and a scope (global, role, agent), so that rules are explicit and reviewable.
- AC1: Invalid policies are rejected with a clear validation error.
- AC2: Conflicting or unreachable rules produce lint warnings.

**US-POL-02 — Default deny and deny wins** · MVP · P-2
As a security officer, I want anything not explicitly allowed to be denied, and explicit denies to override allows, so that mistakes fail safe.

**US-POL-03 — Roles and permissions** · MVP · P-1
As an admin, I want to give agents roles (read-only, developer, ops, restricted) built from verbs (read, write, modify, delete, execute) on resource patterns, so that each agent can do only what it needs.

**US-POL-04 — Restricted resources and prohibited patterns** · MVP · P-2
As a security officer, I want lists of restricted resources (for example `/etc/**`, `.env`, production DB) and prohibited command patterns (for example `rm -rf /`, `DROP DATABASE`), so that the most dangerous actions are blocked outright.

**US-POL-05 — Test a policy before saving** · MVP · P-1
As an admin, I want to run a sample action against draft policies and see the result, so that I don't break production agents with a bad rule.

**US-POL-06 — Versioning and rollback** · MVP · P-1, P-4
As an admin, I want every policy change versioned with author and time, and the ability to roll back, so that changes are traceable and reversible.

**US-POL-07 — Default policy pack** · MVP · P-1
As an admin, I want a sensible default policy set out of the box, so that a new install is safe on day one.

**US-POL-08 — Dashboard user roles** · MVP · P-1
As an admin, I want SuperAdmin, Approver and Auditor roles for dashboard users, so that auditors cannot approve and approvers cannot change policies (unless granted).

---

## E. Human Approval Service (APR)

**US-APR-01 — Pause for approval** · MVP · A-1, P-3
As an agent, I want MEDIUM and HIGH actions paused until a human decides, so that I only proceed with authorisation.
- AC1: The SDK can wait (blocking), poll, or receive a callback.
- AC2: If no decision arrives before the TTL (default 30 min), the action is rejected as `APPROVAL_TIMEOUT`.

**US-APR-02 — Review with full context** · MVP · P-2
As an approver, I want to see the agent, exact action payload, risk score, explanation and matched policies, so that I can decide quickly and correctly.

**US-APR-03 — Approve or reject with a reason** · MVP · P-2
As an approver, I want to approve or reject with a reason, so that the decision is recorded and the agent can react.
- AC1: Only users with the Approver role can decide.
- AC2: A request can be decided once; a second decision is rejected.
- AC3: Nobody can approve an action whose agent they own (no self-approval), if the policy requires it.

**US-APR-04 — Approval bound to the exact action** · MVP · P-2
As a security officer, I want an approval to be valid only for the exact action that was approved, so that an agent cannot swap in a different action afterwards.
- AC1: Approval stores a hash of the canonical payload. Execution with any change to the payload fails.
- AC2: An approval can be used once (no replay).
- AC3: Agent status is re-checked when execution resumes.

**US-APR-05 — Flagged HIGH approvals** · MVP · P-2
As a security officer, I want HIGH-risk approvals clearly flagged and to require typing a confirmation, with an optional second approver, so that critical actions get extra care.

**US-APR-06 — Notifications** · MVP (dashboard + webhook), Beta (email, Slack) · P-2
As an approver, I want to be notified of new approval requests, so that agents don't wait longer than necessary.

---

## F. Kill Switch (KILL)

**US-KILL-01 — Suspend one agent** · MVP · P-1
As an admin, I want to suspend and resume a single agent, so that I can stop a misbehaving agent without affecting others.
- AC1: New actions from a suspended agent are rejected within 2 seconds of the suspend.
- AC2: Its pending approvals and execution tokens are invalidated.

**US-KILL-02 — Global emergency stop** · MVP · P-1
As an admin, I want one control that stops all agents, so that I can respond to an incident instantly.
- AC1: Requires a reason and a double confirmation.
- AC2: Takes effect for all agents within 2 seconds.
- AC3: Logged with who, when and why.

**US-KILL-03 — Cancel running work** · MVP · P-1
As an admin, I want in-flight executions cancelled where the executor supports it, so that a long-running destructive command can be interrupted.

---

## G. Cost Tracker (COST)

**US-COST-01 — Report LLM usage** · Beta · P-3
As a developer, I want the SDK to report token usage per LLM call (automatically for LangChain), so that costs are tracked without manual work.

**US-COST-02 — See costs per agent** · Beta · P-1
As an admin, I want total and per-agent cost by day, so that I know which agents are expensive.

**US-COST-03 — Budgets** · Beta · P-1
As an admin, I want a budget per agent with alerts and optional auto-suspend, so that a runaway agent can't run up an unlimited bill.

**US-COST-04 — Editable pricing** · Beta · P-1
As an admin, I want to edit the model pricing table, so that cost calculations stay correct when prices change.

---

## H. Execution Gateway (GW)

**US-GW-01 — Execute only authorised actions** · MVP · P-2
As a security officer, I want every action executed by the gateway only after it verifies the decision and a single-use signed execution token, so that nothing runs without authorisation.

**US-GW-02 — Agents never hold credentials** · MVP · P-2
As a security officer, I want real credentials (DB passwords, API tokens, git keys) held only by the gateway, so that an agent cannot bypass governance by calling resources directly.

**US-GW-03 — Executors for each resource type** · MVP · P-3
As a developer, I want executors for file, terminal, database, HTTP API and git operations, so that my agent's main tool types can be governed. See OQ-06 for MVP limits.

**US-GW-04 — Safe execution** · MVP · P-2
As a security officer, I want executions sandboxed with timeouts, resource limits, path-traversal protection and allow-listed hosts, so that even an approved action has a limited blast radius.

**US-GW-05 — Return results** · MVP · A-1
As an agent, I want stdout, stderr, return values and exit codes returned to me, so that I can continue my task.

**US-GW-06 — Advisory mode** · MVP · P-3
As a developer, I want an option where Reinly only decides and my code executes, so that I can adopt Reinly gradually. The dashboard marks these agents as "advisory — not tamper-proof" (see OQ-05).

---

## SDK (supporting)

**US-SDK-01 — Govern a tool with one decorator** · MVP · P-3 — `@governed` wraps any function or tool.
**US-SDK-02 — Typed exceptions** · MVP · P-3 — `ActionBlocked`, `ApprovalRejected`, `ApprovalTimeout`, `AgentSuspended`.
**US-SDK-03 — Fail closed by default** · MVP · P-3 — if Reinly is unreachable, governed calls raise an error, not run.
**US-SDK-04 — LangChain adapter** · MVP · P-3 — wrap LangChain tools without changing agent code.
**US-SDK-05 — More adapters** · Beta · P-3 — CrewAI, AutoGen, OpenAI Agents, Anthropic tool use, MCP proxy.

## Dashboard (supporting)

**US-DASH-01 — Overview metrics** · MVP · P-1 — active agents, actions today, success/failure, success rate, pending approvals (cost card after Phase 15).
**US-DASH-02 — Live activity feed** · MVP · P-1, P-2 — real-time actions with type, target, risk, status, approval status.
**US-DASH-03 — Risk monitoring** · MVP (basic), Beta (advanced) · P-2 — risk distribution, high-risk and blocked actions.
**US-DASH-04 — Emergency controls always visible** · MVP · P-1 — suspend and global stop reachable from every page.

---

## Coverage check

| Component | Stories | MVP stories |
|---|---|---|
| A Authentication | 6 | 5 |
| B Action Logger | 6 | 5 |
| C Risk Assessment | 6 | 6 |
| D Policy and RBAC | 8 | 8 |
| E Human Approval | 6 | 6 |
| F Kill Switch | 3 | 3 |
| G Cost Tracker | 4 | 0 |
| H Execution Gateway | 6 | 6 |
| SDK | 5 | 4 |
| Dashboard | 4 | 4 |
| **Total** | **54** | **47** |
