# Common developer commands. Run `make help`.
.PHONY: help install check check-backend check-sdk lint format test hooks tasks-progress \
	up down migrate run test-integration

PY_PACKAGES := backend sdk-python

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

install:  ## Install all Python packages in editable mode with dev tools
	for p in $(PY_PACKAGES); do pip install -e "$$p[dev]"; done
	pip install pre-commit pyyaml

hooks:  ## Install git pre-commit hooks
	pre-commit install

check: check-backend check-sdk  ## Lint, type check and test everything

check-backend:  ## Lint, type check and unit-test the backend
	cd backend && ruff check . && ruff format --check . && mypy && pytest -m "not integration"

check-sdk:  ## Lint, type check and test the SDK
	cd sdk-python && ruff check . && ruff format --check . && mypy && pytest

lint:  ## Lint all Python code
	for p in $(PY_PACKAGES); do (cd $$p && ruff check . && ruff format --check .) || exit 1; done

format:  ## Auto-format all Python code
	for p in $(PY_PACKAGES); do (cd $$p && ruff check --fix . && ruff format .); done

test:  ## Run all unit tests
	for p in $(PY_PACKAGES); do (cd $$p && pytest) || exit 1; done

tasks-progress:  ## Print progress per phase from docs/development/tasks.yaml
	python scripts/tasks_progress.py

up:  ## Start local PostgreSQL and Redis (docker compose)
	docker compose up -d --wait postgres redis

down:  ## Stop local services (data is kept)
	docker compose down

# Loads .env (if present) into the environment of the command that follows.
WITH_ENV = set -a; [ -f .env ] && . ./.env; set +a;

migrate:  ## Apply database migrations (reads .env; default is the local compose DB)
	$(WITH_ENV) cd backend && alembic upgrade head

run:  ## Run the API locally with auto-reload on http://127.0.0.1:8000
	$(WITH_ENV) cd backend && uvicorn reinly_server.main:create_app --factory --reload

test-integration:  ## Run backend integration tests (needs `make up` and `make migrate`)
	$(WITH_ENV) cd backend && pytest -m integration
