# 2.3.1 — Wireframes

Status: DRAFT for the clickable prototype review (2.3.3, a human task) and design freeze (2.3.4).

**Clickable wireframe:** [`prototype/index.html`](prototype/index.html). It's a single self-contained file: open it in a browser (no build, no server). Data is fake. Use the menu, click rows, try approving, suspending and stopping all agents. Use `#login` in the URL to see the sign-in screen.

## Screens and what they cover

| Screen | URL | Covers (overview §6, user stories) | Screenshot |
|---|---|---|---|
| Sign in | `#login` | US-AUTH-04, lockout note (4.2.6) | — |
| **Overview** | `#overview` | Main metrics (active agents, actions today, succeeded/failed, success rate, pending approvals, cost placeholder); waiting approvals; latest actions with the decision path; risk today; agent list | [overview](prototype/screenshots/overview.png) |
| **Pending approvals** + approval drawer | `#approvals` | Section 3; US-APR-02/03/05: exact payload, hash, untrusted agent explanation, risk breakdown, required reason, typed hash prefix for flagged (HIGH) approvals | [approval](prototype/screenshots/approval.png) |
| **Live activity** + action drawer | `#feed` | Section 2: type, target, risk score and category, execution and approval status; filters; detail with explanation and timeline (13.4.x) | [feed drawer](prototype/screenshots/feed-drawer.png) |
| **Agents** + agent drawer, register modal | `#agents` | Section 1: identity, status, permissions (roles), current activity; enforcement mode; parent/child; key shown once (13.3.x); suspend/resume (section 7) | — |
| **Policies and roles** | `#policies` | Section 4: list, kinds, scope, dry-run state | — |
| Policy editor + test panel | `#policy-editor` | Section 4: YAML editor with validation and lint warning, simulator (US-POL-05), versions (13.6.x) | [policy](prototype/screenshots/policy.png) |
| **Risk monitoring** | `#risk` | Section 5: distribution over time, riskiest targets, recently blocked (13.7.3; richer analytics in Phase 16) | [risk, dark](prototype/screenshots/risk-dark.png) |
| **Audit log** | `#audit` | US-LOG-03/05: chain index, sealed state, export, chain verification (13.7.4) | — |
| **Costs** | `#cost` | Section 6: empty state until Phase 15, describing what will appear | — |
| **Settings** | `#settings` | People and roles (6.1.5), registered targets (gateway readiness), approval defaults | — |
| **Stop all agents** modal | top bar, every page | Section 7: global kill switch with reason + typed `STOP ALL AGENTS` (US-KILL-02) | [stop](prototype/screenshots/stop.png) |
| Mobile layout | any, ≤ 900 px | Navigation scrolls; stop button stays visible | [mobile](prototype/screenshots/mobile.png) |

## Key layout decisions (for review)

1. **The emergency stop lives in the top bar on every page**, next to the global state ("All agents running" / "All agents stopped"). It's never buried in a settings page. Per-agent suspend is on each agent row and in the agent drawer.
2. **Pending approvals is the second menu item, with a live count.** The overview also opens with the approvals waiting for you, because a waiting agent is the most time-sensitive thing on the screen.
3. **Approvals say in plain words what will run, worked out by Reinly from the exact payload** ([ADR-0009](../architecture/adr/0009-plain-language-approvals.md), proposed; until 13.5.5 the page showed the raw payload first). The payload and its hash are one click away, and open by themselves when Reinly can't explain a request. The agent's own explanation comes after, in a dashed "untrusted" box, so the reviewer reads what will run before reading what the agent claims (T-08, T-10).
4. **Flagged (HIGH) approvals need the first 8 characters of the action hash typed in.** This slows the approver down on purpose (approval fatigue, T-09), and the Approve button stays disabled until the reason and confirmation are both filled in.
5. **The decision path** (seven dots) is shown on every action, so an approver or auditor can see at a glance whether something was blocked by policy, is waiting for a human, or failed in execution.
6. **Advisory agents are labelled "not tamper-proof"** wherever their mode is shown (ADR-0005).
7. **Detail opens in a right-hand drawer**, so you keep your place in the feed or queue. The drawer has a stable URL in the real app (13.4.3).

## Questions for the prototype review (2.3.3)

- Is "type the hash prefix" acceptable friction for HIGH approvals, or should it only apply to irreversible actions?
- Should Auditors see full payloads, or redacted ones only?
- Do approvers want a "batch approve" for identical MEDIUM actions? (Not in the wireframe, because it works against approval binding and fatigue mitigation. Proposed answer: no.)
- Is the decision-path legend clear without explanation?
