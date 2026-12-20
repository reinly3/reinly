# 1.1.1 — Open Questions from the Project Overview Review

Status: DRAFT — to be answered in the stakeholder review meeting.

I reviewed the project overview (the project description) and the detailed schedule. Each question below names the decision it blocks. Fill in the "Decision" column during the meeting. Questions marked **Blocking** must be answered before Phase 2 (Architecture and Design) starts in W3.

## A. Product and positioning

| ID | Question | Why it matters / blocks | Proposed default | Decision |
|---|---|---|---|---|
| OQ-01 | **Blocking.** Microsoft released the open-source (MIT) Agent Governance Toolkit, which covers policy enforcement, approvals and a kill switch, and Drata has a commercial agent governance product. Do we build everything ourselves, build on top of AGT or OPA/Cedar for policies, or narrow our focus? See `07-competitive-review.md`. | Changes Phase 6 scope (own policy language vs OPA/Cedar) and our pitch. | Keep our own engine for MVP. Make the **out-of-process execution gateway** (agents never hold credentials) the main differentiator. Make policies exportable to OPA/Cedar later. | |
| OQ-02 | Who is the first customer: our own team, an internal pilot, a startup, or a regulated enterprise? | Drives NFRs (multi-tenancy, SSO, compliance mapping), and who to pilot with in 14.13. | Small engineering teams that run coding/ops agents (like ours). Enterprise features come after v1.0. | |
| OQ-03 | Is Reinly open source, open core, or closed source? | Affects licence (1.2.x, 19.11), repo layout and the competitive position against AGT. | Open core: SDK and gateway open, dashboard and analytics commercial. Decide before the first public release. | |
| OQ-04 | Is the deliverable a self-hosted product, a hosted SaaS, or both? | Affects auth, tenancy, data residency and deployment work (Phase 3, 18). | Self-hosted, single tenant for MVP (matches the schedule's assumptions). | |

## B. Scope and architecture

| ID | Question | Why it matters / blocks | Proposed default | Decision |
|---|---|---|---|---|
| OQ-05 | **Blocking.** Is the execution gateway mandatory for every action, or can some actions use "advisory mode" (the SDK asks for a decision, then the agent runs the action itself)? | Advisory mode can be bypassed. Mandatory mode needs executors for every resource type, which is the largest piece of work (Phase 10). | Both modes. Advisory mode is labelled "not tamper-proof" in the dashboard. Mandatory mode is required for anything above LOW risk. | |
| OQ-06 | **Blocking.** Which resource types are in the MVP? The overview lists files, terminal, databases, APIs and git commits. | Each one is an executor plus a risk feature extractor. | All five, but only PostgreSQL for databases and only local git for commits. | |
| OQ-07 | How do approvals reach the approver in the MVP: dashboard only, or also email/Slack? | 9.13 (email/webhook) and 17.9 (Slack). | Dashboard plus a webhook in MVP. Slack in beta. | |
| OQ-08 | What happens to an agent while it waits for approval: does it block, or carry on with other work? | SDK design (12.1.7) and adapter behaviour. | Block by default with a configurable timeout. Async mode is available. | |
| OQ-09 | How long can an approval stay pending before it expires? | Approval TTL (9.4). | 30 minutes, configurable per policy. | |
| OQ-10 | Does a HIGH-risk approval need two approvers (four-eyes)? | 9.11 says "optional second approver". | Optional per policy, off by default. | |
| OQ-11 | In multi-agent systems, does a child agent inherit its parent's permissions, or only a subset of them? | Identity model (2.1.8, 4.1.8). | A subset only. A child can never have more permissions than its parent. | |
| OQ-12 | Should Reinly also inspect LLM prompts and outputs (prompt-injection detection), or only actions? | The overview governs actions. Content scanning is what guardrail tools do. | Actions only. Integrate with external content scanners later. | |
| OQ-13 | Is MCP (Model Context Protocol) in scope earlier than W21–W24 (17.7)? | MCP is now the common way agents reach tools, and competitors focus on it. | Consider moving an MCP proxy into beta scope. Decide after the MVP demo. | |

## C. Team, schedule and process

| ID | Question | Why it matters / blocks | Proposed default | Decision |
|---|---|---|---|---|
| OQ-14 | **Blocking.** The schedule assumes 5 people. The team is 3 developers (Anish, Riddhi, Zaid). Do we extend the timeline, cut scope, or rely on AI-assisted development? | The schedule has about 515 ideal person-days of work. See R-01 in the risk register. | Rebaseline in 1.2.x: keep the MVP scope and move M4 out, or move beta items out. | |
| OQ-15 | Who owns each area (backend, SDK, dashboard, DevOps/QA)? | Needed for 1.2.10 role assignment and for reviewing AI-written PRs. | Decide at kickoff. | |
| OQ-16 | **Blocking.** Which tech stack? The schedule says Python for the SDK. What about the backend (FastAPI or other) and the dashboard (React or other)? | Phase 3 scaffold. | Python/FastAPI + PostgreSQL + Redis for the backend; React + TypeScript for the dashboard. | **Answered 2026-12-20 (Anish):** Python/FastAPI + PostgreSQL + Redis for the backend (as built); React + TypeScript + Vite for the dashboard. See ADR-0003. |
| OQ-17 | Do we use Reinly to govern our own AI development agents ("dogfooding") once the MVP works? | A good pilot (14.13) and a realistic demo. | Yes, from M4. | |
| OQ-18 | Is the GitHub organisation on a plan that supports protected branches on private repos? | Needed to enforce "no direct commits to main". | Check, and upgrade if needed. | |

## D. Compliance and data

| ID | Question | Why it matters / blocks | Proposed default | Decision |
|---|---|---|---|---|
| OQ-19 | How long do we keep audit logs, and can customers delete them? | Retention (5.2.10, 18.7). Deletion conflicts with an append-only log. | 1 year by default, configurable. Deletion only through a recorded retention job. | |
| OQ-20 | Do action parameters ever contain personal data or secrets that must not be stored? | Redaction (5.2.6). | Redact known secret patterns by default. Allow per-field redaction rules. | |
| OQ-21 | Which compliance frameworks matter first (SOC 2, ISO 27001, ISO 42001, EU AI Act)? | 18.15 compliance mapping. | Document a mapping for SOC 2 and the EU AI Act human-oversight requirements in v1.0. No certification. | |

## Gaps found in the overview

1. **Fail-closed behaviour is not stated.** The overview does not say what happens if the governance service is down. The schedule assumes fail-closed (2.1.7, 8.5). Recommend making this an explicit requirement (NFR-07).
2. **"Prohibited" overlaps with policy.** The overview treats PROHIBITED as a risk category, but also says a policy violation overrides the score. Recommend: a policy `deny` always gives PROHIBITED; a very high score alone gives HIGH, never PROHIBITED. Otherwise risk weights could block actions that no policy forbids.
3. **No per-agent rate limits or budgets** in the core MVP. A runaway agent can make thousands of LOW-risk calls. Recommend a basic per-agent rate limit in MVP (US-RISK-06).
4. **Cost tracking** is listed as a core component, but section 9 of the overview puts it after MVP. The schedule follows section 9. The dashboard metric "API and Token Costs" is therefore a placeholder until Phase 15.
