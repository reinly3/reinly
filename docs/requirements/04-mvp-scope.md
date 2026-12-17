# 1.1.4 — MVP Scope vs Post-MVP Scope

Status: DRAFT — needs team sign-off. Depends on answers to OQ-05, OQ-06, OQ-14 and OQ-16.

## MVP definition

The MVP (milestone M4, planned for end of W18) is the eight items in overview section 9:

1. Agent registration and authentication
2. Action interception and logging
3. Configurable policies and permissions
4. Rule-based risk scoring
5. Human approval workflow
6. Controlled execution gateway
7. Basic administrative dashboard
8. Kill switch

**MVP demo test (exit criterion for M4):** a real LangChain agent, governed through the Python SDK, attempts a scripted set of actions across all four risk categories. Every LOW action runs automatically, every MEDIUM/HIGH action waits for a dashboard approval, every PROHIBITED action is blocked, the global kill switch stops the agent within 2 seconds, and every step appears in the tamper-evident audit log.

## In scope for MVP

| Area | Included | Explicitly limited to |
|---|---|---|
| Deployment | Docker Compose, self-hosted, single tenant | One organisation per install |
| SDK | Python, sync and async, `@governed`, context manager | Python 3.11+ |
| Framework adapters | LangChain + plain Python | — |
| Resource types / executors | File, terminal, database, HTTP API, git | PostgreSQL only; local git commit (push behind approval); terminal in a container sandbox |
| Enforcement modes | Gateway (mandatory) and advisory | Advisory labelled "not tamper-proof" |
| Policies | YAML/JSON policies, default deny, deny overrides, roles, restricted resources, prohibited patterns, dry run, versioning, default policy pack | Own policy format (OPA/Cedar export later) |
| Risk | Weighted rules, 0–100 score, thresholds, explanation, command and SQL analysis, rate-based risk | No ML scoring |
| Approval | Dashboard approval, payload hash binding, TTL, single use, no self-approval, flagged HIGH | Notifications: dashboard + webhook |
| Kill switch | Per-agent and global, token invalidation, cancellation where supported | — |
| Audit | Append-only, hash chain, redaction, query, CSV/JSON export, integrity check | — |
| Dashboard | Overview, agents, live feed, approvals, policies, emergency controls, basic risk view, audit viewer | Desktop browsers; English only |
| Auth | Agent API keys + short-lived tokens; admin email/password with JWT | No SSO |

## Post-MVP (Beta, M5 — W19 to W24)

- Cost tracker: token usage reporting, pricing table, per-agent costs, budgets, cost dashboard (Phase 15)
- Advanced analytics: risk trends, anomaly detection, alerting rules, scheduled reports, approval analytics, policy effectiveness (Phase 16)
- Adapters: CrewAI, AutoGen, OpenAI Agents, Anthropic tool use (Phase 17)
- MCP proxy mode — **candidate to move earlier**, see OQ-13
- Slack and email approval notifications
- SSO (OIDC) for the dashboard
- Webhooks and SIEM export
- Log retention configuration

## Post-Beta (v1.0, M6 — W25 to W28)

- TypeScript SDK
- Multi-tenancy (organisations/workspaces) — but the data model must include a tenant field from the start (2.2.1)
- mTLS between SDK and server
- Kubernetes/Helm deployment
- Compliance mapping documents
- External penetration test

## Out of scope (not planned before v1.0)

- Building or running agents (Reinly governs agents; it is not an agent framework)
- Inspecting prompts or model outputs for jailbreaks or unsafe content (OQ-12) — integrate with existing guardrail tools instead
- ML-based risk scoring (only an extension interface in 7.2.10)
- Java/Go SDKs
- Hosted SaaS offering (OQ-04)
- Discovering "shadow" agents that were never registered
- Mobile app

## Scope changes from the original overview

| Change | Reason |
|---|---|
| Added **advisory mode** alongside the gateway | Lets teams adopt gradually; gateway executors for every tool type are a lot of work. Clearly labelled as bypassable. |
| Added **rate-based risk** to MVP | A runaway loop of LOW-risk actions is a real failure mode the overview didn't cover. |
| Clarified **PROHIBITED = policy deny only** | Keeps blocking decisions explainable; scores alone escalate to HIGH (human), not to a silent block. |
| **Tenant field** in the MVP schema | Multi-tenancy is post-MVP, but adding it to every table later is costly. |

## What would be cut first if the schedule slips

In this order, to protect the core safety promise:
1. Git executor (keep file/terminal/DB/API)
2. Advanced dashboard polish (accessibility pass, browser notifications)
3. Rate-based risk hard limits (keep the risk feature)
4. Parent/child agent hierarchy (keep flat agents)

Never cut: fail-closed behaviour, approval binding, audit log integrity, kill switch, gateway-held credentials.
