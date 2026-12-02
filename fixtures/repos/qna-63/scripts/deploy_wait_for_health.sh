#!/bin/sh
# Runs on the VM after `docker compose up -d`, fed over ssh by the
# deploy_full_stack job (.gitlab-ci.yml):
#
#     gcloud compute ssh … --command "sh -s -- <registry image> <tag>" < this file
#
# Waits until /api/health answers ok through nginx. The backend only starts
# uvicorn after `alembic upgrade head` succeeds, so "ok" means the migrations
# ran and the new backend is serving. On timeout it prints the container
# states and the backend's recent logs and exits 1, so a failed migration or
# a crashed backend fails the pipeline instead of passing silently.
#
# The two arguments are only needed to let `docker compose` read the
# deployed file (it references CI_REGISTRY_IMAGE and IMAGE_TAG).
# HEALTH_TIMEOUT_S, HEALTH_URL and APP_DIR can be overridden for testing.

set -u

image=${1:?usage: sh -s -- <CI_REGISTRY_IMAGE> <IMAGE_TAG>}
tag=${2:?usage: sh -s -- <CI_REGISTRY_IMAGE> <IMAGE_TAG>}
timeout=${HEALTH_TIMEOUT_S:-300}
url=${HEALTH_URL:-http://localhost/api/health}
app_dir=${APP_DIR:-/srv/app}

deadline=$(( $(date +%s) + timeout ))
while [ "$(date +%s)" -lt "$deadline" ]; do
  if curl -fsS --max-time 5 "$url" 2>/dev/null | grep -q '"status":"ok"'; then
    echo "health: ok"
    exit 0
  fi
  sleep 5
done

echo "health: no ok answer from $url within ${timeout}s" >&2
sudo CI_REGISTRY_IMAGE="$image" IMAGE_TAG="$tag" APP_DIR="$app_dir" sh -c '
  cd "$APP_DIR" &&
  docker compose ps -a &&
  echo "--- backend logs (last 200 lines) ---" &&
  docker compose logs --no-color --tail 200 backend
' >&2
exit 1
