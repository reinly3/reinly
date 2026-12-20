# ADR-0003: Initial technology stack

- **Status:** Accepted (2026-12-20). The backend stack below was built and merged in Phases 3–12; Anish confirmed React + TypeScript + Vite for the dashboard before Phase 13 (OQ-16).
- **Date:** 2026-12-17 (proposed), 2026-12-20 (accepted)
- **Deciders:** Anish
- **Schedule task / related:** 1.2.1, 1.2.3, OQ-16, NFR-01 to NFR-05

## Context

The schedule fixes Python as the first SDK language. The backend and dashboard stacks are open. Constraints: small team, low decision latency (p95 < 50 ms server side), strong typing on security-critical code, easy self-hosting, cloud neutrality.

## Decision

| Layer | Choice | Why |
|---|---|---|
| Backend language | **Python 3.11+** | Same language as the SDK and the agent frameworks; the team can move between backend and SDK; strict typing with mypy |
| Web framework | **FastAPI** + Pydantic v2 | Async, fast enough for the latency budget, generates the OpenAPI spec (2.2.5) from code, strong validation for the canonical action schema |
| Database | **PostgreSQL 16** | Transactions, row-level append-only enforcement via triggers/permissions, JSONB for action parameters, partitioning for the audit log |
| Cache / pub-sub / queue | **Redis 7** | Kill-switch state, policy cache, live-feed pub/sub (schedule 3.1.3) |
| ORM / migrations | **SQLAlchemy 2.0 + Alembic** | Mature, typed, reversible migrations |
| Dashboard | **React + TypeScript + Vite** | Widely known; good table/chart ecosystems; API client generated from OpenAPI |
| Packaging / tooling | pip/hatchling, Ruff, mypy, pytest; ESLint/Prettier for TS | Fast, standard, enforced in CI |
| Deployment | Docker + Docker Compose (MVP), Helm later | Cloud-neutral, matches the schedule |

## Options considered

| Option | Pros | Cons |
|---|---|---|
| Python/FastAPI (proposed) | One language with SDK; fast development; OpenAPI built in | Lower raw throughput than Go; GIL (mitigated by async + multiple workers) |
| Go backend | Very fast, single binary, good for the gateway | Second language for a 3-person team; SDK and backend drift apart |
| Node/TypeScript backend | Same language as dashboard | Agent ecosystem is Python-first; less natural for the SDK team |

The execution gateway could later be split into a separate Go service if performance or isolation requires it; the API contract keeps that possible.

## Consequences

- Phase 3 scaffold (3.1.x) follows this stack.
- Performance must be measured early (8.9) to confirm Python meets NFR-01; if not, revisit for the hot path only.
