# 1.1.2 — Personas

Status: DRAFT.

Four primary personas, as named in schedule task 1.1.2, plus one non-human actor. User stories in `03-user-stories.md` refer to these IDs.

---

## P-1 Admin — "Priya, Platform Admin"

**Role:** Runs the Reinly installation for her engineering organisation. Registers agents, sets roles, manages policies, and uses emergency controls.

**Goals**
- Get a new agent governed in minutes, not days.
- One place to see every agent, what it is doing, and whether it is healthy.
- Stop a misbehaving agent immediately.

**Pain points today**
- Agents run with developers' personal credentials. Nobody knows which agent did what.
- Permissions are all-or-nothing: an agent either has shell access or it doesn't.

**Needs from Reinly:** agent registry, RBAC, policy editor, kill switch, health overview.

**Success looks like:** "Every agent we run is registered, scoped to what it needs, and I can stop any of them in under 2 seconds."

---

## P-2 Security Officer / Approver — "Marcus, Security Lead"

**Role:** Responsible for risk. Defines what agents must never do, reviews high-risk actions, and investigates incidents. Often also an approver.

**Goals**
- Destructive and sensitive actions never run without a human decision.
- Rules are enforced the same way every time, not "the model usually follows the prompt".
- Approve or reject quickly, with enough context to decide well.

**Pain points today**
- Guardrails written in prompts can be ignored or overridden by injected text.
- Too many approval requests cause "approval fatigue": he starts clicking approve without reading.

**Needs from Reinly:** prohibited-action rules, risk scores with explanations, approval queue with the exact action payload, risk monitoring.

**Success looks like:** "No action in a prohibited category has ever executed, and I only see approvals that genuinely need me."

---

## P-3 Developer integrating the SDK — "Dev, Agent Engineer"

**Role:** Builds agents with LangChain, CrewAI, AutoGen or plain Python. Adds Reinly to an existing agent.

**Goals**
- Add governance without rewriting the agent: a decorator or wrapper, a few lines of code.
- Clear errors when an action is blocked, so the agent (or he) can react.
- Low latency: governance must not make the agent feel slow.

**Pain points today**
- Each framework has its own tool and callback model.
- Security asks for controls, but nobody gives him a ready-made way to add them.

**Needs from Reinly:** Python SDK, `@governed` decorator, framework adapters, quickstart, typed exceptions, a local mock server for tests.

**Success looks like:** "I governed my LangChain agent in 10 minutes and my tests still pass."

---

## P-4 Auditor — "Aisha, Compliance / Internal Audit"

**Role:** Read-only. Needs evidence of what agents did, who approved what, and that the record has not been changed.

**Goals**
- A complete, tamper-evident history of agent actions, decisions and approvals.
- Export evidence for audits (SOC 2, ISO, customer questionnaires).

**Pain points today**
- Logs are scattered across frameworks, and nothing proves they are complete or unchanged.

**Needs from Reinly:** audit log query and export, integrity verification, approval trail, read-only role.

**Success looks like:** "I can show an auditor every action an agent took last quarter, who approved it, and prove the log has not been altered."

---

## A-1 (non-human actor) — The AI Agent

Not a persona, but the main *caller* of the system. It authenticates with an API key, proposes actions, waits for decisions, and receives results. It must be treated as **untrusted**: it can be confused, prompt-injected or compromised (see `08-threat-model.md`). It must never be able to approve its own actions, change policies, or reach protected resources except through the gateway.

## Persona → dashboard role mapping

| Persona | Dashboard role (schedule 6.1.5) |
|---|---|
| P-1 Admin | SuperAdmin |
| P-2 Security Officer | Approver (and SuperAdmin for policy changes, if granted) |
| P-3 Developer | Usually no dashboard role. Uses the SDK and API keys. May get read access to his own agents later. |
| P-4 Auditor | Auditor (read-only) |
