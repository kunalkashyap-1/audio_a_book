#!/usr/bin/env bash
# Back up the Open Audio Book data directory. Thin wrapper over scripts/backup.py.
#
#   ./scripts/backup.sh [--keep N]
#
# Newest N backups are kept (AAB_BACKUP_KEEP, default 7).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  echo "no python3 found" >&2
  exit 1
fi

exec "$PY" scripts/backup.py "$@"
