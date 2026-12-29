#!/usr/bin/env bash
# Push a clean release commit to the Pi and restart the services.
#
# Until the Pi pulls from git on its own, this is the deploy command: commit your work,
# then run it from the repository root. It refuses a dirty working tree and mirrors the
# tree (deletions included) but never ships local state: no venv, node_modules, build
# output, caches, database or .env.
#
#   ./deploy/sync-to-pi.sh            # sync + restart services
#   ./deploy/sync-to-pi.sh --no-restart
#
# Override the target with AAB_DEPLOY_HOST / AAB_DEPLOY_DIR. SSH must already work
# (`ssh pi`), and the account needs passwordless sudo for the restart.
set -euo pipefail

HOST="${AAB_DEPLOY_HOST:-pi}"
REMOTE_DIR="${AAB_DEPLOY_DIR:-open_audio_book}"
RESTART=1
case "${1:-}" in
  --no-restart) RESTART=0 ;;
  "") ;;
  *) echo "usage: $0 [--no-restart]" >&2; exit 2 ;;
esac

cd "$(dirname "$0")/.."

# Deploy only clean release commits: an uncommitted tree makes the Pi impossible to
# reproduce from git and risks shipping half-finished work.
if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
  echo "refusing to deploy: working tree has uncommitted changes" >&2
  git status --short >&2
  exit 1
fi

echo "syncing $(pwd) -> $HOST:$REMOTE_DIR"
rsync -a --delete \
  --exclude .env \
  --exclude .git \
  --exclude .next \
  --exclude .pytest_cache \
  --exclude .venv \
  --exclude __pycache__ \
  --exclude '*.pyc' \
  --exclude deploy_tmp \
  --exclude node_modules \
  --exclude var \
  --exclude venv \
  ./ "$HOST:$REMOTE_DIR/"

if [ "$RESTART" = 1 ]; then
  echo "restarting aab-api and aab-worker"
  ssh "$HOST" 'sudo systemctl restart aab-api aab-worker && systemctl is-active aab-api aab-worker'
fi

echo "done"
