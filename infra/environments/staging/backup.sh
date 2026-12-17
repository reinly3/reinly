#!/usr/bin/env bash
# Staging database backup (task 3.2.6), run on the host. Usage: ./backup.sh [label]
# Runs pg_dump inside the postgres container, writes ./backups/reinly-<label|timestamp>.dump
# with a .sha256, optionally encrypts with age, and keeps the newest $BACKUP_KEEP.
# Schedule it with cron, e.g.:  15 2 * * *  cd /opt/reinly && ./backup.sh >> backups/backup.log 2>&1
# Restore: infra/scripts/db-restore.sh (see infra/environments/README.md).
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env.staging; set +a

label="${1:-$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p backups && umask 077
file="backups/reinly-$label.dump"

docker compose -f compose.staging.yaml exec -T postgres \
  pg_dump --format=custom --compress=6 --no-owner --no-privileges -U "$POSTGRES_USER" "$POSTGRES_DB" > "$file.partial"
mv "$file.partial" "$file"

if [[ -n "${BACKUP_AGE_RECIPIENT:-}" ]]; then
  age --recipient "$BACKUP_AGE_RECIPIENT" --output "$file.age" "$file" && rm -f "$file"
  file="$file.age"
fi
(cd backups && sha256sum "$(basename "$file")" > "$(basename "$file").sha256")

mapfile -t old < <(ls -1t backups/reinly-*.dump backups/reinly-*.dump.age 2>/dev/null | tail -n +"$((${BACKUP_KEEP:-14} + 1))")
for f in "${old[@]}"; do rm -f "$f" "$f.sha256"; done
echo "$file"
