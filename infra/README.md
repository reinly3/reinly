# infra — deployment and environments

| Path | What |
|---|---|
| `../compose.yaml` | Local stack: PostgreSQL, Redis, and with profiles the API (`app`) and Jaeger + Prometheus (`observability`) |
| `../backend/Dockerfile` | API image (non-root, slim, health check); also runs migrations and seed |
| `environments/README.md` | Environments, staging setup runbook, backup and restore |
| `environments/staging/` | Staging compose file, Caddy TLS proxy, deploy and backup scripts, env template |
| `scripts/db-backup.sh`, `scripts/db-restore.sh` | Backup / verified, all-or-nothing restore |
| `observability/prometheus.yml` | Local Prometheus scrape config |

CI/CD lives in `../.github/workflows/` (`ci.yml`: tests, image build and scan, dependency audit; `cd.yml`: push image and deploy to staging on merge to `main`). Kubernetes/Helm comes in Phase 18 (18.17).
