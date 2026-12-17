# Contributing to Reinly

1. **Set up:** `make install && make hooks`, then `cp .env.example .env`.
2. **Pick a task** from `docs/development/tasks.yaml` (`python scripts/tasks_progress.py --next 10`) or its GitHub issue.
3. **Branch** from `main`: `<type>/<task-id>-<short-description>`.
4. **Code** following [coding standards](docs/development/CODING_STANDARDS.md); run `make check`.
5. **Open a PR** using the template; meet the [Definition of Done](docs/development/DEFINITION_OF_DONE.md).
6. **Review** rules and merging: [branching and reviews](docs/development/BRANCHING_AND_REVIEWS.md).

Secrets: never in git — see [SECRETS.md](docs/development/SECRETS.md).
Architecture decisions: [ADRs](docs/architecture/adr/).
AI coding agents: follow [CLAUDE.md](CLAUDE.md).

**Security issues:** do not open a public issue for anything that could let actions bypass governance or leak secrets; contact the maintainers privately.
