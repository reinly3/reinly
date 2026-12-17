# Reinly

> Governance and control layer for autonomous AI agents: every agent action is checked against policy, risk-scored, approved by a human when needed, executed through a controlled gateway, and logged.

![License](https://img.shields.io/badge/license-MIT-blue.svg)

**Status:** early development, Phase 1 (Discovery and Setup). There is no usable software yet.

## What Reinly does

AI agents can now edit files, run shell commands, query databases, call APIs and commit code. Reinly sits between agents and those resources:

```
AI agent → Reinly SDK → Authentication → Action log → Policy & RBAC → Risk score → Decision
                                                                                 ├─ LOW         → execute automatically
                                                                                 ├─ MEDIUM      → human approval
                                                                                 ├─ HIGH        → flagged human approval
                                                                                 └─ PROHIBITED  → blocked
Approved actions → Execution Gateway (holds the credentials) → resource → result logged → dashboard
```

It works alongside existing agent frameworks (LangChain first; CrewAI, AutoGen and others later). It is not an agent framework, and it is more than observability: it decides what agents are *allowed* to do.

## Repository layout

| Path | Contents |
|---|---|
| [`backend/`](backend/) | Governance server (Python): auth, logging, policy, risk, decisions, approvals, kill switch, gateway |
| [`sdk-python/`](sdk-python/) | Python SDK and framework adapters |
| [`dashboard/`](dashboard/) | Admin web dashboard (from task 13.1.1) |
| [`infra/`](infra/) | Docker, Compose, environments |
| [`docs/requirements/`](docs/requirements/) | Scope, personas, user stories, NFRs, threat model, risk register |
| [`docs/architecture/adr/`](docs/architecture/adr/) | Architecture decision records |
| [`docs/development/`](docs/development/) | Process: branching, coding standards, secrets, Definition of Done, sprints, task list |
| [`scripts/`](scripts/) | Task progress and GitHub issue sync |

## Getting started (contributors)

Requires Python 3.11+, Git, and (from Phase 3) Docker.

```bash
git clone https://github.com/reinly3/reinly.git
cd reinly
python -m venv .venv && source .venv/bin/activate
make install      # editable installs + dev tools + pre-commit
make hooks        # git pre-commit hook
cp .env.example .env
make check        # lint, type check, tests
make tasks-progress
```

See [CONTRIBUTING.md](CONTRIBUTING.md). AI coding agents must follow [CLAUDE.md](CLAUDE.md).

## Project plan

The plan has 20 phases and milestones M0 (kickoff) to M6 (v1.0 release). Live task status is in [`docs/development/tasks.yaml`](docs/development/tasks.yaml) (`make tasks-progress`).

## License

Distributed under the MIT License. See [LICENSE](LICENSE). (The open-source/open-core decision is open question OQ-03.)
