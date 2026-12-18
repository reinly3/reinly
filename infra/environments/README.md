# Environments (task 3.2.3) and staging operations (3.2.4, 3.2.6)

| Environment | Where | How it's run | Data |
|---|---|---|---|
| **local** | Each developer's machine | `make up` + `make run`, or `make stack` (all in Docker); see `docs/development/ONBOARDING.md` | Throwaway; `make seed` |
| **dev** | Same as local. A shared dev server is not planned for the MVP (3-person team). | — | — |
| **test (CI)** | GitHub Actions | Service containers (PostgreSQL 16, Redis 7) per run | Created and destroyed per run |
| **staging** | One Linux VM with Docker (proposed) | `infra/environments/staging/` + CD from `main` | Seed data and demo agents. **No real customer data.** |
| production | Not before v1.0 (Phase 18: HA, Kubernetes/Helm) | — | — |

## Staging: status

**Not provisioned yet.** It needs a VM and a domain, which come from task **1.2.12 (procure accounts)**, a team task. Everything else is ready:

- `compose.staging.yaml`: PostgreSQL, Redis, migrations, API (read-only container, no capabilities, internal network), and a Caddy TLS proxy that also blocks `/metrics` from the internet.
- `deploy.sh`: pre-deploy backup → pull image → migrate → start → wait for `/readyz` → roll back the image if it never becomes ready.
- `backup.sh`: nightly backup via cron, optional age encryption, retention.
- `.github/workflows/cd.yml`: on every merge to `main`, builds, scans and pushes `ghcr.io/reinly3/reinly-api:<sha>`. The staging deploy job switches on when you set the repository variable `STAGING_DEPLOY_ENABLED=true`.

### One-time setup (a human with the VM and DNS does this)

1. **VM:** Ubuntu 24.04 LTS, 2 vCPU / 4 GB RAM / 40 GB disk is enough. Install Docker Engine + the compose plugin, `curl`, and `age` (if encrypting backups). Open only ports 22 (restricted to your IPs), 80 and 443.
2. **Deploy user:** `adduser --disabled-password deploy && usermod -aG docker deploy`. Create an SSH key pair for CI and put the public key in `~deploy/.ssh/authorized_keys`.
3. **Files:** as `deploy`, create `/opt/reinly` and copy in `compose.staging.yaml`, `Caddyfile` (set the real host name), `deploy.sh`, `backup.sh`, plus `infra/scripts/db-restore.sh`.
4. **Secrets:** copy `env.staging.example` to `/opt/reinly/.env.staging`, fill in every value, and `chmod 600`. Never commit this file.
5. **DNS:** point the staging host name at the VM. Caddy gets the TLS certificate on first start.
6. **Registry access:** the image is public if the GHCR package is public. If it's private, run `docker login ghcr.io` on the VM with a read-only token.
7. **First start:** `cd /opt/reinly && REINLY_TAG=main docker compose -f compose.staging.yaml up -d postgres redis caddy && ./deploy.sh main`, then `REINLY_TAG=main docker compose -f compose.staging.yaml run --rm api python -m reinly_server.seed`. The seed prints the bootstrap admin's generated password once: store it in the team password manager (`docs/architecture/12-authentication.md` §3).
8. **Backups:** add the cron line from `backup.sh`, and copy `backups/` off the host (encrypted) daily.
9. **GitHub:** create the environment `staging` (optionally with required reviewers). Add secret `STAGING_SSH_KEY` and variables `STAGING_HOST`, `STAGING_USER=deploy`, `STAGING_KNOWN_HOSTS` (`ssh-keyscan <host>`). Then set the repository variables `IMAGE_PUSH_ENABLED=true` (publishes the image to GHCR; off until a server exists) and `STAGING_DEPLOY_ENABLED=true`.

## Backups and restore (3.2.6)

| What | How |
|---|---|
| Format | `pg_dump` custom format, compressed, without owners or privileges; `.sha256` next to each file |
| Schedule (staging) | Nightly via cron (`backup.sh`), plus one before every deploy (`predeploy-<tag>`) |
| Retention | Newest `BACKUP_KEEP` (default 14) on the host; copies off-host |
| Encryption | Set `BACKUP_AGE_RECIPIENT` to encrypt with [age](https://age-encryption.org) before the file is written |
| Restore | `RESTORE_DATABASE_URL=... infra/scripts/db-restore.sh backups/reinly-<...>.dump` |
| Tested | Every CI run: back up the integration-test database, restore it into a new database, compare row counts |

How a restore works (`db-restore.sh`):

1. It checks the `.sha256` and refuses an unverified file.
2. It converts the **whole** backup to SQL first. A corrupt or truncated backup fails here, before anything changes.
3. It replaces the `reinly` and `gateway` schemas and the Alembic version table in **one transaction**: all or nothing.
4. It refuses to touch `REINLY_ENV=production` unless `RESTORE_CONFIRM=overwrite-production` is set.

The append-only audit-log triggers and checks are part of the backup and come back with the restore.

To restore staging after a bad migration: `./deploy.sh <previous tag>` won't undo schema changes. Instead, stop the API, restore the matching `predeploy-<tag>` backup into the `reinly` database (run `db-restore.sh` from inside the postgres container, or temporarily publish its port to 127.0.0.1), then deploy the previous tag.

**Targets (NFR-10, v1):** RPO ≤ 15 minutes needs continuous WAL archiving (pgBackRest or a managed database), which is planned with HA in Phase 18 (18.11). For staging, nightly + pre-deploy dumps are enough.
