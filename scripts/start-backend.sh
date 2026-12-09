#!/usr/bin/env bash
# Start the complete backend (API + worker) in the background, logging to one file.
#
#   scripts/start-backend.sh [start|stop|restart|status|logs]
#
# Logs go to $AAB_LOG_FILE (default $AAB_HOME/backend.log). API access lines for
# /api/v1/health are filtered out: clients poll health constantly and the lines would
# dominate the file. Everything else (application logs, other requests) is kept.
#
# Settings are read from $AAB_ENV_FILE (default /etc/aab/aab.env), then the repo .env.
# On a Pi deployment systemd owns the services (deploy/systemd); this script is the
# manual/dev alternative and refuses to start when the port is already taken.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -x "$ROOT/venv/bin/python" ]; then
  PY="$ROOT/venv/bin/python"
elif [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

if [ -n "${AAB_ENV_FILE:-}" ]; then
  env_files=("$AAB_ENV_FILE")
else
  # One config location: the project's own .env. /etc/aab/aab.env is the legacy path.
  env_files=("$ROOT/.env" "/etc/aab/aab.env")
fi
for env_file in "${env_files[@]}"; do
  if [ -f "$env_file" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$env_file"
    set +a
    break
  fi
done

AAB_HOME="${AAB_HOME:-$ROOT/var}"
LOG="${AAB_LOG_FILE:-$AAB_HOME/backend.log}"
RUN="${AAB_RUN_DIR:-$AAB_HOME/run}"
HOST="${AAB_API_HOST:-127.0.0.1}"
PORT="${AAB_API_PORT:-8000}"
mkdir -p "$(dirname "$LOG")" "$RUN"

# Health polls are noise; keep every other line.
api_log_filter() {
  grep --line-buffered -v -E 'GET /api/v1/health|GET /health'
}

port_busy() {
  (exec 3<>"/dev/tcp/$HOST/$PORT") 2>/dev/null && exec 3>&- && return 0
  return 1
}

pid_running() {
  local pidfile="$1"
  [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null
}

start() {
  if pid_running "$RUN/api.pid" || pid_running "$RUN/worker.pid"; then
    echo "backend already running (see: $0 status)"
    return 0
  fi
  if port_busy; then
    echo "port $PORT is already in use - is systemd running the services?" >&2
    echo "stop them first: sudo systemctl stop aab-api aab-worker" >&2
    return 1
  fi
  echo "$(date -Is) ---- starting backend ----" >> "$LOG"
  # Process substitution keeps $! as the python pid while filtering its output.
  # nohup lets the backend outlive the terminal that started it.
  nohup "$PY" -m uvicorn services.api.main:app --host "$HOST" --port "$PORT" \
    > >(api_log_filter >> "$LOG") 2>&1 &
  echo $! > "$RUN/api.pid"
  nohup "$PY" -m services.worker.worker.main >> "$LOG" 2>&1 &
  echo $! > "$RUN/worker.pid"
  sleep 1
  echo "started: api $(cat "$RUN/api.pid") on $HOST:$PORT, worker $(cat "$RUN/worker.pid")"
  echo "logs:   $LOG"
}

stop() {
  local stopped=0
  for name in api worker; do
    local pidfile="$RUN/$name.pid"
    pid_running "$pidfile" || { rm -f "$pidfile"; continue; }
    local pid
    pid="$(cat "$pidfile")"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
    rm -f "$pidfile"
    echo "stopped $name ($pid)"
    stopped=1
  done
  [ "$stopped" = 1 ] || echo "backend not running"
}

status() {
  for name in api worker; do
    if pid_running "$RUN/$name.pid"; then
      echo "$name: running (pid $(cat "$RUN/$name.pid"))"
    else
      echo "$name: stopped"
    fi
  done
  echo "log:    $LOG"
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  logs) tail -n 100 -f "$LOG" ;;
  *) echo "usage: $0 [start|stop|restart|status|logs]" >&2; exit 2 ;;
esac
