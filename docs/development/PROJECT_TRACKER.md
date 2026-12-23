# 1.2.5 — Project Tracker

Status: IN PLACE for phases 1–2; later phases are synced as the team reaches them.

## Source of truth: `tasks.yaml`

[`tasks.yaml`](tasks.yaml) holds all 365 tasks from the detailed project schedule, plus tasks the team adds later (such as 13.6.6), with ID, title, phase, milestone, estimate, dependencies, executor and status. It is checked in CI (`scripts/tasks_progress.py` validates IDs, statuses and dependencies).

Why a file and not only GitHub Issues: status changes are reviewed in the same PR as the work, the history is in git, and AI agents can read it to pick the next ready task.

```bash
make tasks-progress                          # progress per phase
python scripts/tasks_progress.py --next 10   # next tasks whose dependencies are done
```

### Status values

`todo` → `in_progress` → `review` (PR open) → `done` (PR merged / sign-off recorded). `blocked` with a note in the PR or issue.

### Executor values

- `ai` — an AI agent can implement it. A human always reviews and merges the PR.
- `human` — needs people: meetings, sign-offs, decisions, external penetration tests, pilots.

The classification was made by keyword and should be corrected by the team as needed (37 tasks are currently `human`).

## GitHub Issues and Milestones

`scripts/sync_issues.py` creates and updates, from `tasks.yaml`:

- **Milestones** M0–M7.
- **Labels**: `phase 1` … `phase 20`, `status: …`, `executor: ai` / `executor: human`.
- **Issues** titled `[<task id>] <title>`, with estimate, dependencies, milestone and executor in the body. Issues for `done` tasks are closed.

It is idempotent (matches issues by the `[<task id>]` prefix), so re-running it only applies changes.

```bash
python scripts/sync_issues.py --phases 1 2 --dry-run   # preview
python scripts/sync_issues.py --phases 3               # create the next phase's issues
```

Issues are synced phase by phase, a sprint ahead of the work, rather than all 365 at once — this keeps the issue list readable.

## Workflow

1. At sprint planning, sync the upcoming phase's issues and pick ready tasks (`--next`).
2. Assign the issue; set the task to `in_progress` in `tasks.yaml` in your first commit.
3. Open a PR titled `[<task id>] …` with `Closes #<issue>` in the description; set status `review`.
4. On merge, status `done` (part of the PR). Run the sync script to update labels.
