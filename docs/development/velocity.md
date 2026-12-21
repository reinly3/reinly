# Velocity and schedule update (task 14.11)

Status: written at the end of Phase 14 (2026-12-21). This is input for the team's planning; the dates themselves are a team decision (M4 sign-off, 14.12).

## 1. What actually happened

The schedule assumed three people working through 20 phases over about 28 weeks (W1–W28). In practice, the AI-executable work for Phases 1–14 was implemented in **about five calendar days** (repository created 2026-12-14; PRs #1–#86 merged 2026-12-17 to 2026-12-21), with every change going through a draft PR and human merge.

| Phase | AI tasks done | Estimated person-days (AI tasks) | Human tasks done | Human tasks open |
|---|---|---|---|---|
| 1 Discovery and setup | 16/16 | 19.5 | 2/5 | 3 (kickoff 1.2.10, M0 sign-off, account procurement) |
| 2 Architecture and design | 18/18 | 33.0 | 0/2 | 2 (prototype review, M1 design freeze) |
| 3 Foundation and infrastructure | 18/20 | 21.0 | — | Staging deploy (3.2.3, 3.2.4) waits for a server |
| 4–12 Backend, SDK | 164/164 | 214.0 | 0/6 | 6 (security review, calibration, M2/M3 reviews, pen test, SDK feedback) |
| 13 Dashboard | 33/33 | 47.0 | — | — |
| 14 MVP integration and testing | 8/9 in review (14.16, tagging the release, waits for M4) | 15.0 | 0/7 | 7 (security review, demo, feedback, M4, pilot ×3) |

**Finding:** implementation is no longer the constraint. **Human tasks are**: reviews, sign-offs, decisions and anything needing accounts or a server. Every milestone (M0–M4) is formally open because its human sign-off hasn't happened, although the code for it is merged.

## 2. Open human items blocking the next milestones

1. **A staging server** (1.2.12, 3.2.3). This blocks the load test on representative hardware (D3), the pilot (14.13), and image publishing.
2. **Security reviews:** login (4.2.9), gateway pen test (10.3.4), OWASP round 1 (14.5).
3. **Decisions:** 08 §5, the API key prefix, OQ-01, OQ-05, OQ-06 and OQ-14, and the approval `confirmation_hint` field (D5).
4. **Milestone sign-offs:** M0–M4.
5. **Risk weight calibration** (7.2.8) and SDK developer feedback (12.2.8).

## 3. Proposed adjustment to Phases 15–19

Keep the order, but re-plan around review capacity instead of implementation time:

| Phase | Original weeks | Proposal |
|---|---|---|
| 15 Cost tracker | W19–W20 | Can start now. Low risk, outside the decision path |
| 16 Analytics and risk monitoring | W20–W22 | After 15. Reuses the dashboard and events |
| 17 Adapters (CrewAI, AutoGen, …) | W21–W24 | Can run alongside 15–16. Needs the 12.2.8 SDK feedback first, so the base API is settled |
| 18 Hardening, security, performance | W23–W26 | **Pull forward the performance items** (D3, 18.9) and the result reconciler (D4) to straight after the pilot starts. Security reviews (human) should be booked now; they take calendar time |
| 19 Documentation, packaging, release | W25–W28 | Dashboard packaging (D9) moves to now, because the pilot needs it |

Rule of thumb for planning: **one human review or decision per working day** is the realistic pace for a three-person team. Plan the PR flow to match it: keep PRs to one phase or less, and merge before the next one starts, so reviews don't stack up (the stacked-PR mishap in Phases 8–11 came from that).
