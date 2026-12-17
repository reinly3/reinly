# Testing (task 3.2.8)

Three levels of tests, chosen with pytest markers:

| Level | Where | Marker | Needs | Runs in CI |
|---|---|---|---|---|
| **Unit** | `backend/tests/unit/`, `sdk-python/tests/unit/` | (none) | Nothing: a fake container with in-memory Redis and fake readiness checks | Python 3.11, 3.12, 3.13 |
| **Contract** | `backend/tests/contract/` | `contract` (added automatically) | Nothing | With unit tests |
| **Integration** | `backend/tests/integration/` | `integration` (added automatically) | PostgreSQL + Redis (`make up`) | Service containers, plus migrations, seed, backup/restore |

```bash
make check-backend          # lint, types, unit + contract tests
make up && make migrate
make test-integration       # integration tests
cd backend && pytest -m contract   # only contract tests
```

## What each level is for

- **Unit:** logic and HTTP behaviour of one piece at a time: config validation, redaction, error responses, request IDs, rate limiting, metrics, tracing. Use `tests/unit/fakes.py` (`FakeRedis`, `ok_check`) and `build_app()` from `tests/unit/conftest.py` rather than real services.
- **Contract:** the running app must match the reviewed API design in `docs/architecture/api/openapi.yaml`:
  - every route the app serves exists in the design with the same method and `operationId`;
  - real responses validate against the design's schemas (`Health`, `Problem`, …).
  A new endpoint therefore needs the design updated in the same PR. When the governance endpoints arrive (Phase 4+), add a contract test per endpoint for its success and main error responses.
- **Integration:** real PostgreSQL and Redis: migrations (up → down → up), repositories and services, DB constraints and triggers, readiness against real services, the rate limiter against real Redis, idempotent seed.

Design artefacts have their own checks: `scripts/validate_design.py` (schemas, examples, policy tests, risk examples, OpenAPI consistency) and `--db` (schema.sql behaviour).

## Fixtures and seed data (3.2.7)

- `python -m reinly_server.seed` (`make seed`) creates the data a fresh environment needs, idempotently, and refuses production. It grows with each phase: agents and users in Phase 4, the default policy pack in Phase 6.
- Integration fixtures (`tests/integration/conftest.py`): `container` (real resources) and `session` (rolled back after each test). Use unique names (e.g. `uuid4().hex[:8]`) so tests don't depend on each other.

## Rules (from CLAUDE.md and the Definition of Done)

- Every behaviour change has a test, including its failure paths. On the decision path, include a test that proves it **fails closed**.
- Never weaken a test to get a green build. If a test is wrong, fix it in a separate, explained change.
- Fake secrets in tests are assembled at runtime (e.g. `"AKIA" + "…"`), so secret scanners don't flag them. Don't add scanner exceptions for test data.
- Coverage targets: ≥ 90% on decision-path modules once they exist, ≥ 80% elsewhere.
