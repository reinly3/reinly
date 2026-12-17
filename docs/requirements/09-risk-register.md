# 1.1.9 — Risk Register

Status: DRAFT. Review every sprint. Owners are to be assigned at kickoff (1.2.10).

Scoring: Probability (P) and Impact (I) from 1 (low) to 5 (high). **Score = P × I.** 15+ = red, 8–14 = amber, below 8 = green.

## Register

| ID | Risk | Category | P | I | Score | Mitigation | Trigger / early warning | Owner | Status |
|---|---|---|---|---|---|---|---|---|---|
| R-01 | **Team is 3 people, schedule assumes 5.** Estimates total about 515 ideal person-days against roughly 420 available person-days for 3 people over 28 weeks at full time, before allowing for meetings and focus loss. | Schedule | 5 | 5 | **25** | Re-baseline the plan in 1.2.x (OQ-14): move M4 out, or move beta scope after v1.0. Use AI-assisted development with mandatory human review. Track velocity from sprint 1 (14.11). | Sprint 1–2 velocity below 70% of plan | | Open |
| R-02 | **Gateway can be bypassed** (agents keep real credentials or network access), making governance cosmetic | Technical / security | 4 | 5 | **20** | No-bypass design (2.1.5); credential vault (10.3.1); network isolation guide; bypass test suite (10.3.3); pen test (10.3.4). | Any pilot deployment where agents still have direct credentials | | Open |
| R-03 | **Competitor overlap**: Microsoft AGT (free, MIT) and Drata cover much of our feature list | Market | 4 | 4 | **16** | Position on the non-bypassable gateway and exact-action approval binding (07-competitive-review.md); decide OQ-01; plan OPA/Cedar compatibility; re-review at M4. | AGT adds an out-of-process gateway; pilot users ask "why not AGT?" | | Open |
| R-04 | **Latency** of governance makes agents feel slow; developers disable it | Technical | 3 | 4 | 12 | Performance budgets (NFR-01 to NFR-04); measure from the first end-to-end test; caching of policies; async logging where safe. | p95 above target in 8.9 or 14.4 | | Open |
| R-05 | **Poor risk tuning**: too many approvals (fatigue) or dangerous actions scored LOW | Technical / product | 4 | 4 | **16** | 200+ labelled test set (7.2.7); calibration with security stakeholders (7.2.8); SM-05, SM-12, SM-15 tracked; weight tuning (16.9). | Approval share > 20% in pilot; any dangerous action labelled LOW in tests | | Open |
| R-06 | **Terminal sandbox escape** or executor flaw allows harmful execution | Security | 3 | 5 | **15** | Container sandbox, non-root, no network, read-only mounts (10.2.9); pen test; use a proven sandbox technology instead of building one. | Pen-test findings | | Open |
| R-07 | **Framework API churn** breaks adapters (LangChain changes frequently) | Technical | 4 | 3 | 12 | Thin adapters on a standard interface (12.2.1); compatibility CI (17.12); pin supported versions. | Adapter CI failures on new framework releases | | Open |
| R-08 | **Scope creep** (analytics, more adapters, SaaS) before the core is solid | Schedule | 4 | 3 | 12 | MVP scope signed off (04-mvp-scope.md); changes go through the backlog and need team agreement. | New features added mid-sprint | | Open |
| R-09 | **Approval wait blocks agents** for long periods; frameworks time out | Technical / product | 3 | 3 | 9 | Blocking with timeout, async and callback modes (12.1.7); TTL (9.4); notifications (9.12, 9.13). | Median approval time > 5 min (SM-13) | | Open |
| R-10 | **Fail-closed causes outages**: a governance outage stops all agents | Operational | 3 | 4 | 12 | HA in v1 (18.10, 18.11); clear runbook; health monitoring; documented and audited emergency bypass procedure for admins only (to be designed — must not be usable by agents). | Repeated governance downtime in staging/pilot | | Open |
| R-11 | **Secrets leakage** through logs, audit records or the dashboard | Security | 3 | 4 | 12 | Redaction (5.2.6); structured logging deny-list (3.1.9); secrets audit (18.5). | Secrets found in logs during review | | Open |
| R-12 | **Key-person dependency**: with 3 people, one absence stalls an area | Resourcing | 4 | 3 | 12 | Every area has a secondary owner; docs-first (ADRs, architecture docs); PR reviews spread across the team. | One person is the only reviewer of an area for 2+ sprints | | Open |
| R-13 | **AI-generated code quality**: subtle bugs or security flaws in code written by AI agents slip through review | Process / security | 3 | 4 | 12 | Mandatory human review; CI tests and scanning; AI never merges; extra review for decision-path code (policy, risk, approval, gateway). | Defects traced to unreviewed or rubber-stamped PRs | | Open |
| R-14 | **Audit log growth** degrades query performance | Technical | 3 | 3 | 9 | Indexes, partitioning by date, retention (5.2.10); performance target NFR-21. | Query p95 > 1 s in load tests | | Open |
| R-15 | **Multi-tenancy retrofit** is expensive if not planned | Technical | 3 | 3 | 9 | Tenant field in the schema from the first migration (NFR-22). | Schema reviewed without tenant ID | | Open |
| R-16 | **Regulatory changes** (EU AI Act human-oversight rules) shift requirements | Compliance | 2 | 3 | 6 | Keep compliance mapping as documentation (18.15); track EU AI Act timelines. | New guidance affecting human oversight | | Open |
| R-17 | **GitHub plan does not support branch protection** on the private repo, so "no direct commits to main" is not enforced | Process | 3 | 3 | 9 | Check org plan (OQ-18); upgrade or move the repo to a plan that supports it. | Direct push to main succeeds | | Open |
| R-18 | **Dependency or supply-chain compromise** | Security | 2 | 5 | 10 | Pinned dependencies, vulnerability scanning (3.2.9), license audit (18.16). | Scanner alerts | | Open |

## Heat map (current)

| | I=1 | I=2 | I=3 | I=4 | I=5 |
|---|---|---|---|---|---|
| **P=5** | | | | | R-01 |
| **P=4** | | | R-07, R-08, R-12 | R-03, R-05 | R-02 |
| **P=3** | | | R-09, R-14, R-15, R-17 | R-04, R-10, R-11, R-13 | R-06 |
| **P=2** | | | R-16 | | R-18 |
| **P=1** | | | | | |

## Top 5 to act on now

1. **R-01** — re-baseline the schedule for a 3-person team before sprint 1 ends.
2. **R-02** — make the no-bypass design the first architecture decision (2.1.5).
3. **R-03** — decide positioning against Microsoft AGT (OQ-01).
4. **R-05** — start collecting labelled sample actions now, not in W9.
5. **R-06** — choose a proven sandbox approach during Phase 2.

## Change log

| Date | Change | By |
|---|---|---|
| 2026-12-17 | Initial register created from 1.1 review | Claude (draft for team review) |
