# backend — Reinly governance server

The Python service every governed action goes through: authentication, action logging, policy and RBAC, risk assessment, decisions, human approval, kill switch and the execution gateway. Architecture: [docs/architecture](../docs/architecture/README.md).

Status: **service scaffold (Phases 3.1–3.2).** It has configuration, structured logging, request IDs, error handling, the database and Redis layers, migrations, health endpoints, metrics, tracing and rate limiting. Governance features start in Phase 4.

## Run it locally

```bash
cp .env.example .env            # from the repo root; local-only placeholder values
make up                         # PostgreSQL 16 + Redis 7 in Docker
make install                    # editable installs + dev tools
make migrate                    # alembic upgrade head
make run                        # http://127.0.0.1:8000/healthz, /readyz, /docs
```

Or run it directly: `python -m reinly_server`, or `uvicorn reinly_server.main:create_app --factory`.

## Tests

| Command | What it runs | Needs |
|---|---|---|
| `make check-backend` | ruff, ruff format, mypy --strict, unit tests (`-m "not integration"`) | nothing |
| `make test-integration` | Integration tests: migrations up/down/up, repositories, readiness against real services | `make up` |

In CI, unit tests run on Python 3.11, 3.12 and 3.13, and integration tests run against PostgreSQL 16 and Redis 7 service containers.

## Layout

```
src/reinly_server/
  main.py              create_app(): app factory (lifespan, middleware, error handlers, routers)
  __main__.py          python -m reinly_server
  core/
    config.py          Settings from REINLY_* env vars and secret files; refuses placeholders outside local/test   (3.1.8)
    log_config.py      JSON logging, one object per line, redacted                                             (3.1.9)
    redaction.py       Secret redaction for logs and stored payloads                                           (3.1.9)
    request_context.py Request ID context variable                                                             (3.1.7)
    middleware.py      Request ID header, access log, last-resort 500 handling                                 (3.1.6, 3.1.7)
    errors.py          ErrorCode catalogue, ReinlyError, RFC 9457 Problem Details handlers                     (3.1.6)
    ids.py             Prefixed ULIDs (agt_…, act_…)
    db.py              SQLAlchemy 2.0 async engine, Base, naming conventions                                  (3.1.4)
    redis_client.py    Redis client with short timeouts                                                        (3.1.3)
    container.py       Container: settings, engine, sessions, Redis, readiness checks                          (3.1.5)
    deps.py            FastAPI dependencies: SessionDep, RedisDep, SettingsDep                                 (3.1.5)
    repository.py      Repository[Model] and Service base classes                                              (3.1.5)
    rate_limit.py      Redis fixed-window rate limiter middleware, fails closed                                (3.2.10)
    metrics.py         Prometheus metrics + /metrics                                                           (3.2.5)
    tracing.py         OpenTelemetry tracing (off unless an OTLP endpoint is configured)                       (3.2.5)
  health/router.py     /healthz, /readyz                                                                       (3.1.1)
  seed.py              python -m reinly_server.seed: idempotent seed data                                      (3.2.7)
  tenancy/             Tenant model, repository, service (first table; example of the layering)
  models.py            Imports all models for Alembic
migrations/            Alembic (async). 0001: schemas reinly + gateway, reinly.tenants                         (3.1.4)
tests/unit/            No services needed (fake container)
tests/contract/        App vs docs/architecture/api/openapi.yaml (no services)                                  (3.2.8)
tests/integration/     Marked "integration"; need PostgreSQL + Redis
Dockerfile             API image: non-root, health check; also runs migrations and seed                        (3.2.1)
```

## Conventions that matter here

- **Fail closed.** If the database or Redis is unavailable, requests get `503 GOVERNANCE_UNAVAILABLE` and `/readyz` returns 503. Nothing continues "without the database".
- **Errors** are `application/problem+json` with a stable `code` from `ErrorCode`. A unit test keeps the codes identical to the OpenAPI contract and the error catalogue. Unexpected exceptions return `500 INTERNAL_ERROR` with no internal detail.
- **Logs** are JSON with the request ID. Never log raw action parameters or request bodies. Secrets are redacted anyway, as a safety net.
- **Layering:** routes → services → repositories. Repositories never commit; the request's session (`SessionDep`) commits on success and rolls back on error. Modules call each other's services, never each other's repositories (ADR-0004).
- **Configuration:** add new settings to `Settings` and `.env.example`. Secrets are `SecretStr`.
- Database roles (`reinly_app`, `reinly_sealer`, `reinly_gateway`, `reinly_readonly`) are created by the deployment, not by migrations. See `docs/architecture/database/schema.sql`.
