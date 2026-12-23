# 21. Admin dashboard (Phase 13)

Status: Phase 13 complete (part 1 in PR #85, part 2 in the follow-up PR). Stack per [ADR-0003](adr/0003-tech-stack.md): React 19, TypeScript, Vite, React Router, TanStack Query, `openapi-fetch` over types generated from the OpenAPI spec. Code: [`dashboard/`](../../dashboard/README.md).

## 1. What the dashboard is, and isn't

The dashboard is a client of the public API. It holds no authority of its own: every permission is checked by the API (`x-roles`), and the UI only hides what a role can't do. A bug in the dashboard can show the wrong thing; it cannot let an action through.

## 2. Sessions

- Admins sign in with `POST /v1/admin/auth/login`. The access and refresh tokens are kept **in memory only**, never in browser storage or cookies, so reloading or closing the tab ends the session.
- The access token is refreshed at 80 % of its lifetime. Refresh tokens are single-use (rotated by the server), so concurrent refreshes share one request.
- A 401 on any API call triggers one refresh and one retry. If the refresh fails the session ends and the sign-in page says why.

Trade-off: a reload signs you out. Keeping the refresh token in an `HttpOnly` cookie would survive reloads without exposing it to scripts; that needs a server change (cookie issue, CSRF protection) and is left for a later task.

## 3. Live updates

`GET /v1/events/stream` (09-live-events.md) is read with `fetch`, because `EventSource` can't send an `Authorization` header and tokens never go in URLs. The client:

- resumes with `Last-Event-ID` and drops duplicate IDs (delivery is at least once);
- backs off between reconnects (server `retry`, doubled per failure, capped at 30 s, with jitter);
- refreshes the token on 401, and stops when the session has ended;
- on `resync.required` refetches every view over REST.

Events carry IDs and outcomes only (09 §5). The dashboard never renders an event's payload; it uses events to mark cached views stale (`LiveProvider.queriesFor`), and the views refetch the details over REST, where role checks and redaction apply. Overview numbers also refetch every 30 s in case the stream is down.

### Server side (added in this phase)

- `GET /v1/events/stream`: tenant feed, any dashboard role, `types=` (exact or `prefix.*`) and `agent_id=` filters, `resync.required` when the resume point was trimmed. The admin is authorised when the stream opens; the stream closes after `REINLY_CONTROL_STREAM_MAX_S` and the client reconnects with a current token.
- `GET /v1/metrics/overview`: today's counters from PostgreSQL; "today" is local midnight in the `tz` the browser sends (UTC by default).
- SSE endpoints read Redis through a second client whose read timeout covers `REINLY_CONTROL_STREAM_BLOCK_MS`. The main client keeps its short timeout so the decision path fails fast. Before this change an idle stream raised a Redis timeout after 200 ms (this affected the Phase 11 agent control stream too).

## 4. Screens in this release

| Screen | Tasks |
|---|---|
| Sign in, app shell, role-aware menu, error boundary | 13.1.1–13.1.7 |
| Overview: ledger strip, waiting approvals, latest actions, risk today, agents | 13.2.1–13.2.3 |
| Agents: list, register with reveal-once key, drawer with recent actions, suspend/resume | 13.3.1, 13.3.2, 13.7.1 |
| Live activity: filters in the URL, drawer with payload, risk breakdown, matched rules, timeline | 13.4.1–13.4.3 |
| Pending approvals: list, drawer with exact payload and hash, reason, typed hash prefix for flagged | 13.5.1–13.5.3 |
| Policies: list and read-only source | 13.6.1 |
| Stop all agents (top bar, every page), risk view, audit log with export, costs (placeholder in Phase 13; the full page and budgets arrived in Phase 15, see 22-cost-tracker.md) | 13.7.2–13.7.4, 13.2.3 |

Part 2 adds:

| Screen | Tasks |
|---|---|
| Agent page (`/agents/:id`): stats over the last 100 actions, history, identity, child agents, API keys (super admin and auditor), role editing (super admin) | 13.3.3, 13.3.4 |
| Desktop alerts for new approvals (opt-in, no payload in the alert) and the waiting count in the tab title | 13.5.4 |
| Policy page (`/policies/:id`, `/policies/new`): form mode for restricted resources and approval requirements, YAML mode, server-side check, save with optimistic locking (`If-Match`), version history with rollback, and a simulator that can test unsaved changes | 13.6.2–13.6.5 |
| Playwright end-to-end tests against a real API (approve, reject, stop all, suspend one) and an axe-core accessibility pass on every screen, a phone-width check and a keyboard check | 13.7.6, 13.7.7 |

The policy form only opens documents it can represent completely (Policy documents whose rules match on resources, optionally scoped by role). Anything else stays in YAML mode, so the form never drops part of a policy.

Task 13.6.6 made both kinds of document usable without knowing the policy language:

- **New role** and **New policy** are separate buttons. Roles have their own form, with the same rule: a role the form can't show completely (labels, a bare `**`, a verb with no meaning for its resource) stays in YAML.
- The forms use plain words (`lib/resources.ts`). `reports/` stands for `file:workspace:reports/**`; a pattern that wouldn't translate back exactly is shown unchanged.
- Templates (`lib/policyTemplates.ts`) fill in the form, and a summary says in plain English what the document does before it is saved.
- **YAML** mode is the same document for people who know the language. The server validates every save, whichever mode was used.

## 5. Security rules in the code

- The approval page describes a request in plain words (`lib/describeAction.ts`, ADR-0009). The words come only from the stored payload; fields without wording are listed, hidden characters are shown, and a request that can't be fully explained opens the exact payload with a warning.
- Agent text is rendered as text, never HTML (ESLint bans `dangerouslySetInnerHTML`), and is boxed as "Agent's own explanation (untrusted)".
- ESLint bans `localStorage`. Nothing sensitive is written to browser storage.
- Mutations are never retried automatically (a vote or a stop must not be sent twice); queries are retried only on network errors and 5xx.
- Flagged approvals need the first 8 hex characters of the action hash, typed by the approver. The UI works the prefix out the same way the server does and doesn't display it as a hint.
- When the kill-switch state can't be read, the top bar says "Stop state unknown" rather than "All agents running".
