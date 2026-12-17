# 1.2.9 — Sprint Cadence and Ceremonies

Status: PROPOSED — agree at kickoff (1.2.10). Times are in IST (UTC+05:30).

## Cadence

- **2-week sprints**, Monday to Friday of the following week. Sprint *n* covers schedule weeks W(2n−1) and W(2n): sprint 1 = W1–W2, sprint 2 = W3–W4, and so on.
- Milestones fall at sprint ends: M0 end of sprint 1, M1 end of sprint 2, M2 end of sprint 5, M3 end of sprint 7, M4 end of sprint 9.
- Capacity planning uses the team's **measured** velocity (ideal days completed per sprint), not the schedule's estimates, from sprint 3 onward (see risk R-01).

## Ceremonies (kept light for a 3-person team)

| Ceremony | When | Length | Output |
|---|---|---|---|
| Sprint planning | Sprint day 1 (Monday) | 60 min | Sprint goal; tasks picked from `tasks.yaml` (ready = dependencies done) and assigned; AI-agent tasks chosen and scoped |
| Daily check-in | Every working day | 15 min, or async in the team channel | What I did / will do / what's blocking me; AI PRs waiting for review |
| Backlog refinement | Mid-sprint (day 6) | 45 min | Next sprint's tasks clarified, split if > 3 days, acceptance criteria clear |
| Sprint review / demo | Last day | 45 min | Working software shown; milestone sign-off when one falls due |
| Retrospective | Last day, after review | 30 min | 1–3 concrete improvements, recorded in `docs/development/retros/` |

## Working agreements

- PR reviews within 1 working day; reviewing is part of everyone's sprint capacity (budget ~20% of time, more once AI agents are producing PRs).
- Work in progress limit: at most 2 open PRs per person (including AI PRs they are responsible for reviewing).
- A task that slips beyond one sprint gets split or re-estimated at refinement.
- Blocked for more than half a day → say so in the channel and mark the task `blocked` in `tasks.yaml`.
- Decisions with lasting impact are recorded as ADRs (`docs/architecture/adr/`).

## Tools

- **Task status:** `docs/development/tasks.yaml` (source of truth) synced to GitHub Issues and Milestones (see `PROJECT_TRACKER.md`).
- **Board:** a GitHub Project board over the issues, grouped by status label (create when the team starts sprint 1).
- **Communication channel:** decide at kickoff (Slack, Discord, WhatsApp, Teams).
