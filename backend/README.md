# backend — Reinly governance server

Python service that every governed action goes through: authentication, action logging, policy and RBAC, risk assessment, decision engine, human approval, kill switch and the execution gateway.

Status: **empty skeleton**. The service scaffold (config, logging, health endpoint, database) starts in schedule Phase 3 (task 3.1.1). Tech stack is proposed in [ADR-0003](../docs/architecture/adr/0003-tech-stack.md).

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
make -C .. check-backend   # lint, type check, tests
```

Layout: `src/reinly_server/` for code, `tests/unit/` (no external services), `tests/integration/` (needs `docker compose up`, marked `@pytest.mark.integration`).
