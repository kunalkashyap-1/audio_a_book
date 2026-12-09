#!/usr/bin/env bash
# Promote (or demote) an existing account. This is the only supported way to grant
# admin besides running the equivalent UPDATE directly in the database.
#
#   ./scripts/make-admin.sh owner@example.com
#   ./scripts/make-admin.sh --demote owner@example.com
#
# Uses the repository's .env and virtualenv; works on the Pi and on a dev box.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
fi

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  for candidate in "$ROOT/.venv/bin/python" "$ROOT/venv/bin/python"; do
    if [ -x "$candidate" ]; then
      PYTHON="$candidate"
      break
    fi
  done
fi
PYTHON="${PYTHON:-python3}"

exec "$PYTHON" "$ROOT/scripts/make_admin.py" "$@"
