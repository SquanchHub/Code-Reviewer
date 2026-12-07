#!/bin/bash
# Runs on the VM as root, piped in by the CI deploy job (.gitlab-ci.yml, `deploy`).
# Unpacks the commit's tracked files from /tmp/viva.tgz into /opt/viva/app and rebuilds the
# stack there. The secrets stay in /opt/viva/.env, written by hand on the VM and never in git.
#
# bash reads a piped script as it runs, so a command that read stdin would swallow the rest of
# it: everything is inside main(), parsed whole before anything runs, and the docker calls get
# </dev/null.
set -euo pipefail

main() {

cd /opt/viva
if [ ! -f .env ]; then
  echo "/opt/viva/.env is missing: write it on the VM from .env.example first" >&2
  exit 1
fi

rm -rf app.new
mkdir app.new
tar -xzf /tmp/viva.tgz -C app.new
rm -f /tmp/viva.tgz
ln -s ../.env app.new/.env

# Swap in the new tree. The compose project name is fixed in docker-compose.yml, so the
# containers and named volumes (the database included) carry over from the last deploy.
rm -rf app.old
if [ -d app ]; then mv app app.old; fi
mv app.new app

# If the new tree fails to build or start, put the last tree back and start it again, so the
# site keeps serving the last good commit. The job still fails, so the pipeline shows it.
# (A migration that already ran stays applied: write migrations the old code can live with.)
rollback() {
  echo "deploy failed: restoring the previous tree" >&2
  if [ -d /opt/viva/app.old ]; then
    rm -rf /opt/viva/app.failed && mv /opt/viva/app /opt/viva/app.failed
    mv /opt/viva/app.old /opt/viva/app
    if ! (cd /opt/viva/app && docker compose up -d --build --remove-orphans </dev/null); then
      echo "the previous tree did not start either" >&2
    fi
  fi
  exit 1
}

# The worker has no healthcheck and the CI job only checks /api/health, so a worker that
# crash-loops would leave uploads queued behind a green deploy. It must still be running, on
# the same restart count, after a while.
worker_state() {
  local id
  id=$(docker compose ps -q worker </dev/null)
  [ -n "$id" ] || return 1
  docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$id" </dev/null
}
worker_steady() {
  local before after
  before=$(worker_state) || return 1
  sleep 20
  after=$(worker_state) || return 1
  [ "$before" = "$after" ] && [ "${after%% *}" = "true" ]
}

cd app
docker compose up -d --build --remove-orphans </dev/null || rollback
if ! worker_steady; then
  echo "the worker is not staying up" >&2
  if ! docker compose logs --tail 30 worker </dev/null >&2; then
    echo "(no worker logs)" >&2
  fi
  rollback
fi
docker image prune -f </dev/null
}

main "$@"
