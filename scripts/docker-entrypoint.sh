#!/usr/bin/env bash
# One image, several roles. Compose sets AAB_ROLE; `docker run` defaults to api + worker.
set -euo pipefail

PORT="${PORT:-8000}"
role="${AAB_ROLE:-all}"

# The launch profile speaks with Kokoro (Apache-2.0, CPU). The weights live in the
# shared data volume; fetch them once on first start. Offline installs keep working —
# the provider chain falls back to the built-in test voice if this fails.
ensure_models() {
  case "${AAB_TTS_PROVIDER:-auto}" in
    fake|none) return 0 ;;
  esac
  models="${AAB_MODELS_DIR:-/data/models}"
  if [ -f "$models/kokoro-v1.0.int8.onnx" ] && [ -f "$models/voices-v1.0.bin" ]; then
    return 0
  fi
  echo "Kokoro weights missing in $models; fetching (first run only)…"
  if timeout 1800 bash scripts/setup_tts.sh; then
    return 0
  fi
  echo "WARNING: could not fetch Kokoro weights; falling back to the built-in test voice." >&2
}

api() {
  ensure_models
  exec uvicorn services.api.main:app --host 0.0.0.0 --port "$PORT"
}

worker() {
  ensure_models
  exec python -m services.worker.worker.main
}

all() {
  ensure_models
  uvicorn services.api.main:app --host 0.0.0.0 --port "$PORT" &
  api_pid=$!
  python -m services.worker.worker.main &
  worker_pid=$!

  # Forward a stop request to both children and wait for them, so an in-flight job can
  # requeue itself instead of being killed and left leased.
  shutdown() {
    kill -TERM "$api_pid" "$worker_pid" 2>/dev/null || true
  }
  trap 'shutdown; exit 143' INT TERM
  trap shutdown EXIT

  set +e
  wait -n "$api_pid" "$worker_pid"
  status=$?
  set -e
  shutdown
  wait "$api_pid" "$worker_pid" 2>/dev/null || true
  return "$status"
}

case "$role" in
  api) api ;;
  worker) worker ;;
  all) all ;;
  models)
    echo "Downloading Kokoro weights into ${AAB_MODELS_DIR:-/data/models} …"
    exec bash scripts/setup_tts.sh
    ;;
  *)
    echo "unknown AAB_ROLE: $role (expected api, worker, all or models)" >&2
    exit 2
    ;;
esac
