# Operations runbook v1 (task 14.10)

For whoever runs a Reinly environment (staging, or a pilot install). It covers deploying, rolling back, backups, emergency stop and the common incidents. Details live in the linked documents; this page is the order of operations.

**Golden rule:** Reinly fails closed. When something is wrong, agents get refused, not allowed. A wave of `503 GOVERNANCE_UNAVAILABLE` errors means a dependency is down: fix the dependency, don't loosen Reinly.

## 1. What runs where

| Piece | Runs as | Health |
|---|---|---|
| API (`reinly-api` image) | Container, port 8000 behind the Caddy TLS proxy | `/healthz` (process up), `/readyz` (database and Redis reachable) |
| Background workers (audit sealer, outbox relay, approval sweeper, notifier) | Inside each API process | Logs; outbox backlog in `/metrics` |
| Gateway (same image, gateway entry point) | Its own container on an internal network, reachable only from the API | API logs show `EXECUTOR_UNAVAILABLE` when it is down |
| PostgreSQL 16 | Container with a named volume | `pg_isready` |
| Redis 7 | Container | `redis-cli ping` |
| Dashboard | Static files (`dashboard/dist`) served by the proxy, with `/v1` proxied to the API | Not packaged yet: see defect D9 in `docs/testing/mvp-test-report.md` |

Staging files: `infra/environments/staging/` (compose file, Caddyfile, `deploy.sh`, `backup.sh`, env template). One-time setup: `infra/environments/README.md`.

## 2. Deploy

Normal path: merging to `main` builds, scans and pushes `ghcr.io/reinly3/reinly-api:<sha>`, then the `staging` job runs `deploy.sh <sha>` on the host. Both are switched off until the staging VM exists (`IMAGE_PUSH_ENABLED`, `STAGING_DEPLOY_ENABLED`).

Manual deploy, on the host as `deploy`:

```bash
cd /opt/reinly
./deploy.sh <image tag>      # backup → pull → migrate → start → wait for /readyz
```

`deploy.sh` takes a database backup first, runs the migrations, starts the new API, and waits up to 60 s for `/readyz`. If the new version never becomes ready, it restarts the previous image and exits with an error.

After every deploy:

1. `curl -fsS https://<host>/readyz` should return 200.
2. Sign in to the dashboard. The top bar should say "All agents running" (or "stopped" if that's intended).
3. Propose one LOW test action with a test agent, and check it appears in Live activity within 2 s.

## 3. Roll back

| Situation | Do this |
|---|---|
| New image is broken, no migration in the release | `./deploy.sh <previous tag>` (the tag is in `.current-tag` before the deploy, and in the CD log) |
| New image is broken **and** the release had a migration | Migrations are **forward-only**. Rolling back the image alone can leave an old API on a new schema. Stop the API, restore the pre-deploy backup (§4, file `backups/reinly-predeploy-<tag>-*.dump`), then `./deploy.sh <previous tag>`. Anything written after the backup is lost, so tell the team |
| Bad policy or risk weights, not a bad release | Don't redeploy. Roll the policy back in the dashboard (Policies → Versions → Roll back), or put the previous risk config version back through `PUT /v1/risk/config` |

## 4. Backups and restore

- **Nightly:** `backup.sh` from cron, e.g. `15 2 * * *`. It writes `backups/reinly-<timestamp>.dump` and a `.sha256`, can encrypt with `age`, and keeps the newest `BACKUP_KEEP` (14 by default). Copy backups off the host daily.
- **Before every deploy:** `deploy.sh` runs `backup.sh predeploy-<tag>`.
- **Restore:**
  ```bash
  docker compose -f compose.staging.yaml stop api
  RESTORE_DATABASE_URL=<target> ./db-restore.sh backups/reinly-<...>.dump
  docker compose -f compose.staging.yaml start api
  ```
  The script checks the checksum and restores all-or-nothing in one transaction. It refuses production unless `RESTORE_CONFIRM=overwrite-production` is set.
- **Test a restore monthly** into a scratch database (CI already does a round trip on every PR).
- After a restore, check the audit chain: `POST /v1/audit/verify` (dashboard: Audit log). Entries written after the backup are gone, so the chain ends at the backup point.

## 5. Emergency: stop the agents

1. **All agents:** dashboard → **Stop all agents** (super admin), with a reason and the phrase `STOP ALL AGENTS`. If the dashboard is unreachable:
   ```bash
   curl -X POST https://<host>/v1/kill-switch/global/engage \
     -H "Authorization: Bearer <admin access token>" -H "Content-Type: application/json" \
     -d '{"reason":"<why>","confirmation":"STOP ALL AGENTS"}'
   ```
   It takes effect within about 2 s on every API instance. Running gateway actions are cancelled where possible, and pending approvals are cancelled.
2. **One agent:** Agents → the agent → **Suspend** (its child agents are suspended too).
3. **If the API itself is compromised:** stop the API and gateway containers. Agents then fail closed because the SDK refuses to run tools without an answer. Rotate credentials (§7) before restarting.
4. Releasing the stop doesn't resume suspended agents or bring back cancelled approvals; agents have to propose again.

## 6. Common incidents

| Symptom | Likely cause | Action |
|---|---|---|
| Every proposal returns `503 GOVERNANCE_UNAVAILABLE`, `/readyz` fails | PostgreSQL down or slow | Check `docker compose ps`, the PostgreSQL logs and disk space. Agents are refused meanwhile (by design) |
| 503 everywhere, `/readyz` shows Redis failing | Redis down (the rate limiter fails closed) | Restart Redis. The kill switch keeps working from PostgreSQL |
| Actions stuck in `executing` | Gateway timed out (outcome unknown, D4) | Check the gateway logs and journal. Don't re-run by hand; settle the action once you know the outcome |
| Many actions `failed` with `EXECUTOR_UNAVAILABLE` | Gateway down | Restart the gateway container. The failed actions must be proposed again |
| Dashboard says "Not live" | `/v1/events/stream` blocked by the proxy, or Redis down | Check that the proxy doesn't buffer SSE (`X-Accel-Buffering: no`) and that Redis is up. Views still refresh every 30 s |
| Approvals pile up | Nobody is on duty, or desktop alerts are off | Approvers can turn on desktop alerts in the top bar. Approvals expire (30 min by default) and the agent is told |
| Locked-out admin | Too many failed logins | Wait for the lockout window to pass, or reset the password: `python -m reinly_server.auth.cli reset-password --email <email>` |

## 7. Secrets and rotation

- Secrets live only in `/opt/reinly/.env.staging` (mode 600) or the CI secret store. Never commit them, paste them in chat, or put them in tickets.
- `REINLY_SECRET_KEY` derives the token-signing and audit-checkpoint keys. Rotating it invalidates every session and agent token (agents re-authenticate with their API keys). Plan it as a maintenance window.
- An agent's API key leaked: revoke it with `DELETE /v1/agents/{id}/keys/{key_id}` (the dashboard lists keys but can't revoke them yet), create a new one with `POST /v1/agents/{id}/keys`, and update the agent's secret store. Suspend the agent first if you suspect misuse.
- An admin password leaked: reset it (§6) and review the audit log for that user's actions.

## 8. Monitoring checklist (daily during the pilot)

- `/readyz` is green, and no 5xx spikes appear in `reinly_http_server_errors`.
- The outbox backlog drains; the dashboard shows "Live".
- The nightly backup ran and was copied off the host.
- Audit chain verification passes (weekly).
- Pending approvals aren't older than their expiry.
