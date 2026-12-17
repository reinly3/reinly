## Task

Schedule task: `<id>` — <title>
Closes #<issue>

## What and why

<!-- A few sentences: what this PR does and why. -->

## Changes

<!-- Main files/areas changed. Call out API, SDK interface, schema or architecture changes. -->

## How it was tested

<!-- Commands run and results. New tests added. Screenshots for UI changes. -->

## Risks and things to check closely

<!-- Security impact, fail-closed behaviour, performance, migrations, anything uncertain. -->

## Checklist (Definition of Done)

- [ ] Scope matches the task; nothing unrelated
- [ ] Tests added/updated, including failure paths; no tests weakened or skipped
- [ ] `make check` passes locally; CI green
- [ ] Decision-path change? Fails closed and has a test proving it (needs 2 approvals)
- [ ] No secrets, tokens or raw action parameters in code, logs or fixtures
- [ ] Docs / OpenAPI / ADR updated if behaviour or design changed
- [ ] `docs/development/tasks.yaml` updated (status, PR number)
- [ ] Written by an AI agent? Marked in the description; a human has read the full diff
