#!/usr/bin/env bash
# Ship the current commit to the EC2 server, restart it and check it from outside.
#
#   bash deploy/deploy.sh            # server = the "ndr-ec2" alias in ~/.ssh/config
#   bash deploy/deploy.sh other-host
#
# Works in Git Bash (Windows), macOS and Linux. Secrets are never sent: the server keeps its own .env.prod.
# See docs/DEPLOY.md.
set -euo pipefail

HOST="${1:-ndr-ec2}"
cd "$(git rev-parse --show-toplevel)"
SHIPPED=(backend deploy compose.ec2.yml frontend/public)

if [ -n "$(git status --porcelain -- "${SHIPPED[@]}")" ]; then
  echo "Uncommitted changes (only committed code is deployed). Commit or stash them first:"
  git status --short -- "${SHIPPED[@]}"
  exit 1
fi

VERSION="$(git rev-parse --short HEAD)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "==> Packaging commit $VERSION ($(git log -1 --format=%s))"
git -c core.autocrlf=false archive --format=tar.gz -o "$TMP/ndr.tgz" HEAD "${SHIPPED[@]}"

echo "==> Copying it to $HOST"
scp -q "$TMP/ndr.tgz" "$HOST:ndr-$VERSION.tgz"

echo "==> Installing and restarting on $HOST (the first build takes a few minutes)"
# The remote script arrives on stdin. It is wrapped in main() so bash reads all of it before running
# anything: a command that reads stdin (docker exec) can't swallow the rest of the script.
ssh "$HOST" bash -s -- "$VERSION" <<'REMOTE'
main() {
set -euo pipefail
VERSION="$1"
cd ~/ndr-rescue
# The server's settings file was called .env before 24 Dec; it is .env.prod now (dev and prod kept apart).
if [ ! -f .env.prod ] && [ -f .env ]; then mv .env .env.prod && echo "    renamed .env to .env.prod"; fi
[ -f .env.prod ] || { echo "~/ndr-rescue/.env.prod is missing: see 'First-time setup' in docs/DEPLOY.md"; exit 1; }
dc() { docker compose -f compose.ec2.yml --env-file .env.prod "$@"; }
grep -q "alias dc=" ~/.bashrc || echo "alias dc='docker compose -f ~/ndr-rescue/compose.ec2.yml --env-file ~/ndr-rescue/.env.prod'" >> ~/.bashrc

PG=ndr-rescue-ec2-postgres-1                  # backed up straight from the container, whatever the old code was
if [ -n "$(docker ps -q -f "name=^${PG}\$")" ]; then
  mkdir -p ~/backups
  docker exec "$PG" pg_dump -U ndr ndr </dev/null | gzip > ~/backups/ndr-$(date -u +%Y%m%d-%H%M%S)-before-$VERSION.sql.gz
  echo "    database backed up in ~/backups"
fi

OLD_CADDY="$(cat deploy/Caddyfile compose.ec2.yml 2>/dev/null | md5sum)"
rm -rf backend deploy compose.ec2.yml          # old code only; .env.prod and the database stay
# The pages folder is emptied, not removed: Caddy has it mounted, and a new folder would not be seen.
mkdir -p frontend/public && find frontend/public -mindepth 1 -delete
tar -xzf ~/ndr-$VERSION.tgz
echo "$VERSION" > DEPLOYED
dc up -d --build --remove-orphans
if [ "$OLD_CADDY" != "$(cat deploy/Caddyfile compose.ec2.yml | md5sum)" ]; then
  dc up -d --force-recreate --no-deps caddy    # Caddy reads its config file only when it starts
  echo "    Caddy restarted with the new config"
fi

echo "    waiting for the app to report healthy..."
status=starting
for _ in $(seq 1 40); do
  status=$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -q app)" 2>/dev/null || echo starting)
  [ "$status" = healthy ] && break
  sleep 3
done
dc ps
if [ "$status" != healthy ]; then
  echo "The app is not healthy. Last log lines:"; dc logs --tail 40 app; exit 1
fi
# Housekeeping; never fails the deploy.
ls -1t ~/ndr-*.tgz 2>/dev/null | tail -n +6 | xargs -r rm -f || true            # keep the last 5 packages
ls -1t ~/backups/*.sql.gz 2>/dev/null | tail -n +11 | xargs -r rm -f || true    # and the last 10 backups
docker image prune -f >/dev/null || true                                        # old images fill the disk
echo "    installed $VERSION"
}
main "$@"
REMOTE

LIVE="$(ssh "$HOST" 'cat ~/ndr-rescue/DEPLOYED' || echo unknown)"   # quoted: ~ is the server's home
if [ "$LIVE" != "$VERSION" ]; then
  echo "The server reports version '$LIVE', not $VERSION: the install did not finish. Nothing else was changed."
  exit 1
fi

DOMAIN="$(ssh "$HOST" "grep '^DOMAIN=' ~/ndr-rescue/.env.prod | cut -d= -f2")"
echo "==> Checking https://$DOMAIN/health from here"
for _ in $(seq 1 24); do
  if out="$(curl -fsS -m 10 "https://$DOMAIN/health" 2>/dev/null)"; then
    echo "    $out"
    echo "Done: commit $VERSION is live at https://$DOMAIN"
    exit 0
  fi
  sleep 5
done
echo "The server is running, but https://$DOMAIN/health did not answer from here."
echo "Check the certificate: ssh $HOST, then: docker compose -f ~/ndr-rescue/compose.ec2.yml logs --tail 50 caddy"
exit 1
