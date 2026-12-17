# Instructions for AI coding agents working on Reinly

Reinly is an AI agent governance platform: it intercepts agent actions, checks policies, scores risk, asks humans for approval, and executes approved actions through a gateway. It is security software. A bug in the decision path can let a dangerous action through. Work accordingly.

## Before you start a task

1. Find the task in `docs/development/tasks.yaml`. Work on **one task** only, and only if its dependencies are `done` (`python scripts/tasks_progress.py --next 10`). Skip tasks with `executor: human`.
2. Read the relevant requirements in `docs/requirements/` (user stories, NFRs, threat model) and the ADRs in `docs/architecture/adr/` for the component you're touching.
3. If the task is unclear or contradicts an ADR or requirement, stop and say so in your report rather than guessing. Never silently change an accepted decision; propose a new ADR instead.

## Rules that are never broken

- **Never commit or push to `main`.** Work on a branch named `ai/<type>/<task-id>-<short-description>` (see `docs/development/BRANCHING_AND_REVIEWS.md`).
- **Never merge a PR, approve a PR, or change branch protection, CI required checks or repository settings.**
- **Open PRs as drafts.** A human reviews every change and decides whether it is ready and whether it merges.
- **Never weaken tests to get a green build**: do not delete or loosen assertions, skip or xfail tests, change expected values to match new output, lower coverage thresholds, or disable lint/type/secret checks. If you believe a test is wrong, leave it failing and explain why in the PR.
- **Never commit secrets** (real keys, passwords, tokens), even in tests. Use obviously fake values. The repository is public.
- **Decision-path code fails closed.** In `auth`, `log`, `policy`, `risk`, `decision`, `approval`, `gateway` and `kill`, any error, timeout or unknown state must result in deny/block, with a test proving it.
- Stay inside the task's scope. No drive-by refactors or dependency additions unrelated to the task.

## Development loop

1. Implement with tests (unit tests always; integration tests when touching DB, Redis, HTTP or the filesystem).
2. Run the checks: `make check` (Ruff lint + format check, mypy strict, pytest).
3. If something fails: diagnose the root cause, fix, re-run. **At most 3 repair attempts.** If checks still fail after the third attempt, stop. Push the branch as a draft PR titled `[<task id>] WIP: …` and write up what fails, what you tried, and your best diagnosis. Do not keep changing code hoping it passes.
4. Update `docs/development/tasks.yaml`: set the task's `status` to `review` and fill in `pr` once the PR exists.

## Pull request contents

Use `.github/pull_request_template.md`. Include:
- The task ID and what was done, in a few sentences.
- Files changed and why.
- Test results (commands run and summary).
- Any change to architecture, the API or the SDK interface.
- Known issues, open questions and anything the reviewer should look at closely.

## Conventions

- Coding standards: `docs/development/CODING_STANDARDS.md`.
- Definition of Done: `docs/development/DEFINITION_OF_DONE.md`.
- Commit messages: Conventional Commits with `Task: <id>` in the body.
- Layout: `backend/` (server), `sdk-python/` (SDK), `dashboard/` (web UI), `infra/`, `docs/`, `scripts/`.
