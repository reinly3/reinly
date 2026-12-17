#!/usr/bin/env bash
# Database backup (task 3.2.6). Usage: db-backup.sh <output-dir>
#
#   REINLY_DATABASE_URL   database to back up (postgresql:// or postgresql+asyncpg://)
#   BACKUP_KEEP           how many backups to keep in <output-dir> (default 14)
#   BACKUP_AGE_RECIPIENT  optional age public key: encrypt the dump (recommended off-host)
#
# Writes reinly-<UTC timestamp>.dump (pg_dump custom format) plus a .sha256 file, and
# prints the path. Exit code is non-zero on any failure; partial files are removed.
set -euo pipefail

out_dir="${1:?usage: db-backup.sh <output-dir>}"
url="${REINLY_DATABASE_URL:?REINLY_DATABASE_URL is not set}"
url="${url/+asyncpg/}"
keep="${BACKUP_KEEP:-14}"

mkdir -p "$out_dir"
umask 077
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$out_dir/reinly-$stamp.dump"
trap 'rm -f "$file.partial"' EXIT

pg_dump --format=custom --compress=6 --no-owner --no-privileges --dbname="$url" --file="$file.partial"
mv "$file.partial" "$file"

if [[ -n "${BACKUP_AGE_RECIPIENT:-}" ]]; then
  age --recipient "$BACKUP_AGE_RECIPIENT" --output "$file.age" "$file"
  rm -f "$file"
  file="$file.age"
fi

(cd "$out_dir" && sha256sum "$(basename "$file")" > "$(basename "$file").sha256")

# Retention: keep the newest $keep backups (and their checksums).
mapfile -t old < <(ls -1t "$out_dir"/reinly-*.dump "$out_dir"/reinly-*.dump.age 2>/dev/null | tail -n +"$((keep + 1))")
for f in "${old[@]}"; do rm -f "$f" "$f.sha256"; done

echo "$file"
