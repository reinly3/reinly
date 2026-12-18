# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Phase 5: `POST /v1/actions` (validation against the canonical schema, normalisation, golden-vector hashing, idempotency keys, logged before evaluation, kill check, fail-closed evaluation step), agent status/long-poll, advisory result reporting and cancel, admin action list and detail; action lifecycle guard in code and in the database; executions table; audit hash-chain sealer with signed checkpoints, verification (API job and CLI), audit query and CSV/JSONL export, monthly partitions and a retention command; transactional outbox relayed to Redis Streams. Every action is blocked (`GOVERNANCE_ERROR`) until the decision engine arrives in Phase 8. Docs: `docs/architecture/14-actions-and-audit-log.md`.
- Phase 4: agent registry (`/v1/agents`, keys, agent teams, deactivation with cascade), agent API key exchange for 15-minute EdDSA tokens (`/v1/auth/token`, `/v1/agents/me`), dashboard login with argon2id, refresh rotation with reuse detection, lockout and per-IP login limit (`/v1/admin/auth/*`), role checks, audit log table with append-only triggers and auth/registry audit events, bootstrap admin in the seed and a user CLI (`python -m reinly_server.auth.cli`). Docs: `docs/architecture/12-authentication.md`, `13-sso-oidc.md`.
- Monorepo layout (`backend/`, `sdk-python/`, `dashboard/`, `infra/`, `docs/`, `scripts/`).
- CI pipeline (lint, type check, tests, package build, secret scan), pre-commit hooks, coding standards.
- Development process docs: branching and reviews, secrets, Definition of Done, release checklist, sprints, project tracker.
- Machine-readable task list (`docs/development/tasks.yaml`) and GitHub issue sync script.
