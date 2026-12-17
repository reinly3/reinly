# ADR-0002: Monorepo layout

- **Status:** Proposed
- **Date:** 2026-12-17
- **Deciders:** to be confirmed at kickoff
- **Schedule task / related:** 1.2.1

## Context

Reinly has a backend service, a Python SDK, a web dashboard, deployment configuration and documentation. They share an API contract (OpenAPI, 2.2.5) and must change together during early development.

## Decision

One repository with top-level folders:

```
backend/      Governance server (Python)
sdk-python/   Python SDK and framework adapters
dashboard/    Admin web dashboard (TypeScript, from 13.1.1)
infra/        Docker, Compose, environments, later Helm
docs/         Requirements, architecture (ADRs), development process
scripts/      Repo tooling (task tracker, issue sync)
.github/      CI workflows, templates
```

Each package is independently buildable with its own `pyproject.toml` / `package.json`; shared tool config (`ruff.toml`, `.editorconfig`, pre-commit) lives at the root. A TypeScript SDK (17.8) will be added as `sdk-typescript/`.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| Monorepo (chosen) | One PR can change API + SDK + dashboard together; one CI; one place for docs and tasks | CI must avoid rebuilding everything on every change as it grows |
| Separate repos per package | Independent release cycles | Cross-repo changes and version coordination are painful for a 3-person team |

## Consequences

- CI runs jobs per package; add path filters when build times grow.
- Packages are versioned together until v1.0.
- The schedule PDF (PR #1) currently sits in `doc/`; move it to `docs/` so all documentation lives in one place.
