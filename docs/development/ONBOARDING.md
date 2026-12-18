# Developer onboarding (task 3.2.11)

You'll go from a fresh clone to a running API in about 15 minutes.

## 1. Install the tools

| Tool | Version | Check |
|---|---|---|
| Git | any recent | `git --version` |
| Python | 3.11, 3.12 or 3.13 | `python3 --version` |
| Docker + Compose plugin | Docker 24+ | `docker compose version` |
| make | any | `make --version` |

## 2. Get the code and set up

```bash
git clone https://github.com/reinly3/reinly.git && cd reinly
python3 -m venv .venv && source .venv/bin/activate
make install        # backend + SDK in editable mode, dev tools, pre-commit
make hooks          # pre-commit hook (ruff, gitleaks, no commits to main)
cp .env.example .env
```

## 3. Run it

**Option A: API from your editor (fast reload).**

```bash
make up             # PostgreSQL 16 + Redis 7 in Docker
make migrate        # create the schema
make seed           # default tenant + bootstrap admin (prints a generated password once)
make run            # http://127.0.0.1:8000/docs
```

**Option B: everything in containers (closest to staging).**

```bash
make stack                 # DB, Redis, migrations, seed, API image on :8000
make logs                  # follow API logs
make stack-observability   # + Jaeger http://127.0.0.1:16686 and Prometheus http://127.0.0.1:9090
make down                  # stop (data kept); `docker compose down -v` also deletes data
```

Check it:

```bash
curl -s localhost:8000/healthz     # {"status":"ok",...}
curl -s localhost:8000/readyz      # {"status":"ok","checks":{"database":"ok","redis":"ok"},...}
curl -s localhost:8000/metrics | head
```

## 4. Test before you push

```bash
make check             # lint, format, mypy --strict, unit + contract tests (backend and SDK)
make test-integration  # needs `make up`
python scripts/validate_design.py   # if you changed docs/architecture
```

## 5. Find your way around

| You want to… | Read |
|---|---|
| Understand what we're building | `README.md`, `docs/requirements/` |
| Understand the design | `docs/architecture/README.md` (start here), the ADRs |
| Pick a task | `make tasks-progress`, `python scripts/tasks_progress.py --next 10`, GitHub issues |
| Know how we work | `CONTRIBUTING.md`, `docs/development/BRANCHING_AND_REVIEWS.md`, `DEFINITION_OF_DONE.md` |
| Write code the house way | `docs/development/CODING_STANDARDS.md`, `backend/README.md` |
| Write tests | `docs/development/TESTING.md` |
| Operate the service | `docs/development/OBSERVABILITY.md`, `infra/environments/README.md` |
| Work with AI coding agents | `CLAUDE.md` |

## Make commands

Run `make help` for the full list. The most used:

| Command | Does |
|---|---|
| `make install` / `make hooks` | Set up the Python environment / git hooks |
| `make up` / `make down` | Start / stop local PostgreSQL and Redis (and any stack containers) |
| `make migrate` / `make seed` | Apply migrations / create seed data |
| `make run` | API with auto-reload |
| `make stack` / `make logs` | Full stack in containers / follow API logs |
| `make check` | Everything CI checks for unit level |
| `make test-integration` | Integration tests |
| `make image` | Build the API image |
| `make backup` / `make restore FILE=…` | Back up / restore the configured database |
| `make tasks-progress` | Progress per phase |

## Troubleshooting

| Symptom | Fix |
|---|---|
| `/readyz` says `database: failed` | `make up`, then check `REINLY_DATABASE_URL` in `.env` |
| Every request returns 503 `GOVERNANCE_UNAVAILABLE` | Redis isn't reachable, so the rate limiter fails closed. Start Redis, or for local work only set `REINLY_RATE_LIMIT_ON_REDIS_ERROR=allow` |
| App refuses to start: "unsafe configuration" | You set `REINLY_ENV` to dev/staging/production with placeholder secrets. Use `local`, or set real secrets |
| Port 5432 or 6379 already in use | Stop your local PostgreSQL or Redis, or change the port mapping in `compose.yaml` |
| `alembic: command not found` | Activate the virtualenv and run `make install` |
