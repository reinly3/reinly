#!/usr/bin/env bash
# Database restore (task 3.2.6). Usage: db-restore.sh <backup-file>
#
#   RESTORE_DATABASE_URL  target database (default: REINLY_DATABASE_URL)
#   REINLY_ENV            if "production", RESTORE_CONFIRM=overwrite-production is required
#   AGE_IDENTITY_FILE     age private key file, for encrypted (.age) backups
#
# Verifies the checksum, then replaces the Reinly schemas (reinly, gateway and the
# Alembic version table) with the backup in ONE transaction: either the whole backup is
# restored or nothing changes. (pg_restore --clean can't drop partitioned tables'
# inherited constraints, so the script drops the schemas itself inside the transaction.)
set -euo pipefail

file="${1:?usage: db-restore.sh <backup-file>}"
target="${RESTORE_DATABASE_URL:-${REINLY_DATABASE_URL:?set RESTORE_DATABASE_URL or REINLY_DATABASE_URL}}"
target="${target/+asyncpg/}"

if [[ "${REINLY_ENV:-}" == "production" && "${RESTORE_CONFIRM:-}" != "overwrite-production" ]]; then
  echo "refusing to restore into production without RESTORE_CONFIRM=overwrite-production" >&2
  exit 2
fi

[[ -f "$file" ]] || { echo "backup not found: $file" >&2; exit 2; }
if [[ -f "$file.sha256" ]]; then
  (cd "$(dirname "$file")" && sha256sum --check --quiet "$(basename "$file").sha256")
else
  echo "no checksum file next to $file; refusing to restore an unverified backup" >&2
  exit 2
fi

# Newer client tools write SQL an older server doesn't understand (e.g. pg_restore 17 emits
# "SET transaction_timeout"). Check before doing anything.
server_major="$(psql --no-psqlrc -tAc "SHOW server_version_num" "$target")"
server_major=$((server_major / 10000))
client_major="$(pg_restore --version | grep -oE '[0-9]+' | head -n1)"
if (( client_major > server_major )); then
  echo "pg_restore $client_major is newer than the server ($server_major); use PostgreSQL $server_major client tools" >&2
  exit 2
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
dump="$file"
if [[ "$file" == *.age ]]; then
  dump="$work/backup.dump"
  age --decrypt --identity "${AGE_IDENTITY_FILE:?AGE_IDENTITY_FILE is required for .age backups}" --output "$dump" "$file"
fi

# 1. Turn the whole backup into SQL first. If the dump is corrupt or truncated this fails
#    here, before anything in the target database is touched.
sql="$work/restore.sql"
{
  echo "SET client_min_messages = warning;"
  echo "DROP SCHEMA IF EXISTS gateway CASCADE;"
  echo "DROP SCHEMA IF EXISTS reinly CASCADE;"
  echo "DROP TABLE IF EXISTS public.alembic_version;"
} > "$sql"
pg_restore --no-owner --no-privileges --file=- "$dump" >> "$sql"

# 2. Apply it in one transaction: all or nothing.
psql --quiet --no-psqlrc --single-transaction --set=ON_ERROR_STOP=1 --dbname="$target" --file="$sql" >/dev/null
echo "restored $file"
