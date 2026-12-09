# Runbook: backup and restore

**Use when:** taking a scheduled backup, moving the install to another machine, recovering
from a bad import or a deleted book or media tree.
**Applies to:** the $0 launch profile — SQLite + local media (ADR-0007).

The manual copy procedure is in the appendix. Prefer `scripts/backup.sh` +
`scripts/restore.sh` (see below).

## Tools

| Tool | Purpose |
|---|---|
| `./scripts/backup.sh` | DB snapshot + media copy into `AAB_BACKUP_DIR` |
| `./scripts/backup.sh --keep 7` | as above, then prune to the newest N |
| `./scripts/backup.sh list` | list backups, newest first |
| `./scripts/backup.sh verify <dir>` | sqlite `integrity_check`, `foreign_key_check`, row counts |
| `./scripts/restore.sh <dir>` | stop → verify → restore → start; stack mode detected |
| `deploy/systemd/aab-backup.service` + `aab-backup.timer` | daily 02:00 backups, `Persistent=true` |

## What to back up

| Path | Why | Replaceable? |
|---|---|---|
| `aab.db` | works, chapters, cast, jobs, render keys, voice profiles, sessions, progress, audit | **No** |
| `media/` | uploads, segment WAVs, chapter masters, manifests | Only by re-render |
| `models/` | Kokoro ONNX weights + voice bank | Yes — `scripts/setup_tts.sh` |

Everything lives under `AAB_HOME` (default `./var`). `models/` is deliberately excluded — it is a
download, not state. Backups live under `AAB_BACKUP_DIR` (default `$AAB_HOME/backups`); point it at
a mounted volume or USB stick for off-box copies.

## Backup

```bash
./scripts/backup.sh                       # → $AAB_HOME/backups/aab-YYYYMMDD-HHMMSS
./scripts/backup.sh --keep 7              # prune older generations
./scripts/backup.sh list
./scripts/backup.sh verify "$(./scripts/backup.sh list 2>/dev/null | head -1 | awk '{print $1}')"
```

Notes:

- The snapshot uses SQLite's backup API — consistent while the API runs. A media rsync-style
  copy is live-safe (segments and masters are content-addressed and append-only).
- After each import session, and nightly if the instance is public, is a reasonable cadence.
  Retention: keep the newest 7 (`AAB_BACKUP_KEEP`).

## Restore

```bash
./scripts/restore.sh <backup-dir>         # full path: stop → verify → copy → start → health check
```

What it does, in order:

1. Stops the stack: `docker compose stop api worker` | `systemctl stop aab-api aab-worker` |
   pkill of the `dev.sh` processes (mode auto-detected).
2. Verifies the backup (`PRAGMA integrity_check` + `PRAGMA foreign_key_check` + row counts).
3. Replaces `aab.db` (dropping stale `aab.db-wal`/`aab.db-shm` first) and `media/` with the backup.
4. Starts the stack and waits for `GET /api/v1/health`.

Verification, in order:

```bash
curl -s localhost:8000/api/v1/health
curl -s localhost:8000/api/books
# then request a chapter the instance has rendered:
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/api/v1/chapters/<chapter_id>/audio
```

A `200` with a manifest proves playback readiness. If the manifest is missing but segments exist,
re-requesting the chapter re-masters from cache without re-synthesising anything.

### Restore drill

1. Take a backup: `./scripts/backup.sh`.
2. Stop the stack. Move the live state aside: `mv var/aab.db var/aab.db.pre` (and `media/`).
3. Delete the copy you'd lose: `rm -rf var/aab.db var/media`.
4. `./scripts/restore.sh <backup-dir>` — expect: verify ok → restored → health 200.
5. Verify as above; then clean up `var/aab.db.pre`.

### Manual fallback (appendix)

```bash
set -euo pipefail
AAB_HOME="${AAB_HOME:-$PWD/var}"
DEST="${1:?usage: backup.sh DEST_DIR}"
mkdir -p "$DEST"
# Consistent database snapshot, safe while the API is running.
.venv/bin/python - "$AAB_HOME/aab.db" "$DEST/aab.db" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
with sqlite3.connect(src) as s, sqlite3.connect(dst) as d:
    s.backup(d)
PY
# Media: content-addressed and append-only, so a live rsync is safe.
rsync -a --delete "$AAB_HOME/media/" "$DEST/media/"
echo "backup written to $DEST"
du -sh "$DEST"
```

## Failure notes

| Symptom | Cause | Action |
|---|---|---|
| `integrity check failed` | torn copy (usually `cp` of a live database) | restore from the previous generation; do not run `VACUUM` on a corrupt file |
| `foreign key violations` | restore from a mixed-generation pair (db newer than media) | restore matching generations |
| manifest 404, segments present | media restored without `media/books` | re-request the chapter; masters rebuild from cached segments |
| chapter `202` forever | no worker running | start the worker (`docker compose up -d worker` / `systemctl start aab-worker`) |
| audio 404 for an old book | media restored from an older generation than the database | restore matching generations, or re-render that chapter |
| `no such table` after restore | a partial `aab.db` copy | re-take the backup; `./scripts/backup.py verify` must pass first |
| backups directory empty | backups go to `$AAB_HOME/backups` by default — check `AAB_BACKUP_DIR` | `ls -la $AAB_HOME/backups` |

There are no replicas at launch. A disk failure without a backup is unrecoverable — that is the
strongest argument for the daily backup and the off-box copy.
