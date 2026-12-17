# Phase 1.1 — Scope and Requirements

Status: **DRAFT for team review**. Nothing here is signed off yet.

These documents are the deliverables for schedule section 1.1 (tasks 1.1.1–1.1.9). The schedule is in `doc/AI_Agent_Governance_Platform_Detailed_Project_Schedule.pdf` (PR #1).

| Task | Document | Needs a human to |
|---|---|---|
| 1.1.1 Review the overview and list open questions | [01-open-questions.md](01-open-questions.md) | Answer the questions in a team meeting |
| 1.1.2 Personas | [02-personas.md](02-personas.md) | Confirm the personas match real target users |
| 1.1.3 User stories for all 8 core components | [03-user-stories.md](03-user-stories.md) | Review priorities and acceptance criteria |
| 1.1.4 MVP scope vs post-MVP scope | [04-mvp-scope.md](04-mvp-scope.md) | Agree and sign off the scope line |
| 1.1.5 Non-functional requirements | [05-non-functional-requirements.md](05-non-functional-requirements.md) | Confirm the target numbers |
| 1.1.6 Success metrics | [06-success-metrics.md](06-success-metrics.md) | Confirm the metrics and targets |
| 1.1.7 Competitive review | [07-competitive-review.md](07-competitive-review.md) | Decide how to position against Microsoft AGT (see OQ-01) |
| 1.1.8 Threat model draft | [08-threat-model.md](08-threat-model.md) | Security review |
| 1.1.9 Risk register | [09-risk-register.md](09-risk-register.md) | Assign owners and review it every sprint |

## How to review

- Comment on the PR line by line. Answer open questions inline in `01-open-questions.md`, in the "Decision" column.
- When the team agrees on a document, change its status line to `APPROVED (date, names)`.
- Section 1.1 counts as done only when every document above is approved. That is the gate for 1.1.4 and for milestone M0.

## Conventions

- IDs are stable and can be referenced from code, tests and later documents: `OQ-xx` open question, `P-x` persona, `US-<COMP>-xx` user story, `NFR-xx`, `SM-xx` success metric, `T-xx` threat, `R-xx` risk.
- "MVP" means milestone M4 (end of W18). "Beta" means M5 (W24). "v1.0" means M6 (W28).
