#!/bin/bash
# Runs on the VM as root, piped in by the CI deploy job (.gitlab-ci.yml, `deploy`).
# Unpacks the commit's tracked files from /tmp/viva.tgz into /opt/viva/app and rebuilds the
# stack there. The secrets stay in /opt/viva/.env, written by hand on the VM and never in git.
set -euo pipefail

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
    if ! (cd /opt/viva/app && docker compose up -d --build --remove-orphans); then
      echo "the previous tree did not start either" >&2
    fi
  fi
  exit 1
}

cd app
docker compose up -d --build --remove-orphans || rollback
docker image prune -f
