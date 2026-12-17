# 1.2.7 — Definition of Done

Status: PROPOSED.

A task is **done** only when all items that apply are true. The PR template repeats this checklist.

## Every task

- [ ] Does what the schedule task (and its user stories / acceptance criteria) says, and nothing unrelated.
- [ ] Merged to `main` through a PR that followed `BRANCHING_AND_REVIEWS.md` (CI green, required approvals).
- [ ] `docs/development/tasks.yaml` updated: status `done`, PR number.
- [ ] No new secrets, debug code, commented-out code or TODOs without a linked issue.

## Code tasks (additionally)

- [ ] Unit tests for new behaviour, including failure paths; integration tests where the code touches DB, Redis, network or the filesystem.
- [ ] Coverage targets met (≥ 90% on decision-path modules, ≥ 80% elsewhere).
- [ ] Lint, format and strict type checks pass.
- [ ] **Decision-path code:** fails closed on errors and has a test proving it; default deny holds.
- [ ] Errors use stable error codes; logs contain no secrets or raw parameters.
- [ ] API changes reflected in the OpenAPI spec; SDK changes reflected in type hints and docstrings.
- [ ] Performance budget respected where one exists (NFR-01 to NFR-04) — measured, not assumed.
- [ ] Database changes come with a reversible migration.

## UI tasks (additionally)

- [ ] Works in the supported browsers at ≥ 1280 px width.
- [ ] Loading, empty and error states handled.
- [ ] Screenshots or a short recording in the PR.
- [ ] Agent-supplied text rendered safely (no HTML injection).

## Documentation tasks (additionally)

- [ ] Reviewed by at least one other team member.
- [ ] Linked from the relevant index (`docs/requirements/README.md`, architecture index, etc.).
- [ ] Status line updated (`DRAFT` → `APPROVED (date, names)`) when the team agrees.

## Human tasks (meetings, sign-offs, reviews)

- [ ] Outcome written down in the repo (decision log, meeting notes or the relevant document) and linked from the task's issue.
- [ ] Follow-up actions captured as issues.

---

# Release Checklist

Used for milestone sign-offs (M2–M6) and every tagged release. Copy into the release PR or issue.

## Before tagging

- [ ] All tasks in the milestone are `done` or explicitly moved to a later milestone (recorded in `tasks.yaml` with a reason).
- [ ] No open critical or high-severity bugs (SM-20).
- [ ] Safety release gates for this milestone pass (`docs/requirements/06-success-metrics.md`, section 1): audit completeness, zero prohibited executions, bypass suite, tamper tests, risk accuracy, fail-closed tests, kill-switch timing, log integrity — as applicable.
- [ ] Performance targets measured and recorded (SM-09, SM-10).
- [ ] Dependency and container scans clean of known critical vulnerabilities.
- [ ] Database migrations tested upgrade **and** downgrade on a copy of staging data.
- [ ] `CHANGELOG.md` updated; breaking changes and upgrade steps listed.
- [ ] Docs updated (quickstart, API reference, configuration) for user-facing changes.
- [ ] Version numbers bumped consistently (backend, SDK, dashboard).

## Release

- [ ] Tag `vX.Y.Z` on `main` (milestone tag `mN` for internal milestones).
- [ ] Build and publish artifacts from CI only (packages, container images) — never from a laptop.
- [ ] Deploy to staging; smoke test the end-to-end flow (propose → decide → approve → execute → audit) and the kill switch.
- [ ] Release notes published.

## After release

- [ ] Monitor errors, latency and fail-closed denials for 48 hours.
- [ ] Rollback plan confirmed (previous image tag + migration downgrade path).
- [ ] Milestone sign-off recorded in `tasks.yaml` (e.g. 1.2.11, 2.3.4, 8.10 …) with date and names.
