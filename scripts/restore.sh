#!/usr/bin/env bash
# Restore Open Audio Book data from a backup taken by scripts/backup.sh.
#
#   scripts/restore.sh <backup-dir> [--stack docker|systemd|native]
#
# Stops the stack, verifies the backup, copies database + media back into the live
# tree, and starts the stack again. Stack mode:
#   docker  — docker compose stop/up (default when the stack runs)
#   systemd — systemctl stop/start aab-api aab-worker
#   native  — pkill of the dev.sh processes (legacy; start dev.sh afterwards)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PY=.venv/bin/python
[ -x "$PY" ] || PY="$(command -v python3)"

ROOT="$PWD"
API_URL="${AAB_API_URL:-http://localhost:8000}"
STACK=""

usage() { echo "usage: scripts/restore.sh <backup-dir> [--stack docker|systemd|native]" >&2; exit 2; }
[ $# -ge 1 ] || usage
BACKUP_DIR="$1"; shift
while [ $# -gt 0 ]; do
  case "$1" in
    --stack) STACK="${2:-}"; shift 2 ;;
    --stack=*) STACK="${1#*=}"; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

detect_stack() {
  if [ -n "$STACK" ]; then
    echo "$STACK"
  elif docker compose ps -q 2>/dev/null | grep -q .; then
    echo docker
  elif systemctl is-active --quiet aab-api 2>/dev/null; then
    echo systemd
  else
    echo native
  fi
}

stop_stack() {
  case "$1" in
    docker) docker compose stop api worker ;;
    systemd) systemctl stop aab-api aab-worker ;;
    native)
      pkill -f "uvicorn services.api.main" 2>/dev/null || true
      pkill -f "python -m services.worker.worker.main" 2>/dev/null || true
      sleep 2
      ;;
  esac
}

start_stack() {
  case "$1" in
    docker) docker compose up -d api worker ;;
    systemd) systemctl start aab-api aab-worker ;;
    native)
      AAB_HOME="${AAB_HOME:-$ROOT/var}" nohup ./scripts/dev.sh >"$ROOT/var/restore-dev.log" 2>&1 &
      echo "started dev.sh (pid $!)"
      ;;
  esac
}

wait_for_health() {
  for _ in $(seq 1 60); do
    curl -fsS "$API_URL/api/v1/health" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

STACK="$(detect_stack)"
echo "restore: stack=$STACK backup=$BACKUP_DIR"

stop_stack "$STACK"
"$PY" scripts/backup.py verify "$BACKUP_DIR"
"$PY" scripts/backup.py restore "$BACKUP_DIR"
start_stack "$STACK"

if wait_for_health; then
  echo "restore: done — API is healthy at $API_URL"
else
  echo "restore: warning — API did not come up within 120s; check logs" >&2
  exit 1
fi
