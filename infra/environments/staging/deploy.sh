#!/usr/bin/env bash
# Runs ON the staging host (called by .github/workflows/cd.yml):  ./deploy.sh <image tag>
# 1. back up the database   2. pull the new image   3. migrate   4. start the API
# 5. wait for /readyz; if it never becomes ready, roll back to the previous image tag.
set -euo pipefail
cd "$(dirname "$0")"

tag="${1:?usage: deploy.sh <image tag>}"
previous="$(cat .current-tag 2>/dev/null || true)"
compose() { REINLY_TAG="$1" docker compose -f compose.staging.yaml "${@:2}"; }

# Pre-deploy backup. Migrations are forward-only, so this is the way back if a migration
# goes wrong (rolling back the image alone doesn't undo schema changes).
./backup.sh "predeploy-$tag"

compose "$tag" pull migrate api
compose "$tag" run --rm migrate
compose "$tag" up -d api

for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/readyz >/dev/null; then
    echo "$tag" > .current-tag
    echo "deployed $tag"
    exit 0
  fi
  sleep 2
done

echo "deploy of $tag is not ready; rolling back to ${previous:-<none>}" >&2
if [[ -n "$previous" ]]; then
  compose "$previous" up -d api
fi
exit 1
