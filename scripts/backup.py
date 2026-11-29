#!/usr/bin/env python3
"""Back up Open Audio Book data: the SQLite database (consistent snapshot) + the media tree.

Subcommands:

  make [--keep N]   create a timestamped backup; prune to the newest N (AAB_BACKUP_KEEP)
  list              list backups (newest first): name, database/media sizes
  verify DIR        integrity check + row counts for a backup
  restore DIR       copy a backup back into the live tree (stop services first)

Environment: AAB_HOME (default ./var), AAB_DATABASE_URL, AAB_MEDIA_DIR,
AAB_BACKUP_DIR (default: AAB_HOME/backups), AAB_BACKUP_KEEP (default: 7).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from sqlalchemy.engine import make_url

from aab_core import Settings

TABLES_TO_COUNT = [
    "works", "revisions", "chapters", "blocks", "characters", "voice_profiles",
    "narration_segments", "render_sets", "audio_renders", "jobs", "job_events",
    "uploads", "users", "sessions", "library_entries", "playback_progress",
    "admin_audit",
]


def db_path(settings: Settings) -> Path:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite":
        raise SystemExit(f"backups require a sqlite database; got: {settings.database_url}")
    return Path(url.database)


def backup_root(settings: Settings) -> Path:
    return Path(os.environ.get("AAB_BACKUP_DIR") or (settings.home / "backups"))


def _backup_sqlite(src: Path, dest: Path) -> None:
    """Consistent snapshot via SQLite's backup API (safe while the API runs)."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dest)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def make_backup(settings: Settings, dest: Path | None = None,
                keep: int | None = None) -> Path:
    dest = dest or backup_root(settings) / time.strftime("aab-%Y%m%d-%H%M%S")
    dest.mkdir(parents=True, exist_ok=False)
    db_file = db_path(settings)
    if not db_file.exists():
        raise SystemExit(f"database not found: {db_file}")
    _backup_sqlite(db_file, dest / "aab.db")
    if settings.media_dir.is_dir():
        shutil.copytree(settings.media_dir, dest / "media", symlinks=True)
    (dest / "backup.json").write_text(json.dumps({
        "name": dest.name,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "database": str(db_file),
        "db_bytes": (dest / "aab.db").stat().st_size,
    }, indent=2) + "\n")
    print(f"backup: {dest}")
    if keep is not None:
        for removed in prune(backup_root(settings), keep):
            print(f"pruned: {removed}")
    return dest


def list_backups(root: Path) -> list[tuple[str, int, int]]:
    """(name, db_bytes, media_bytes), newest first."""
    entries: list[tuple[str, int, int]] = []
    if root.is_dir():
        for path in sorted((p for p in root.iterdir() if (p / "aab.db").exists()),
                           key=lambda p: p.name, reverse=True):
            db_bytes = (path / "aab.db").stat().st_size
            media = path / "media"
            media_bytes = (sum(p.stat().st_size for p in media.rglob("*")
                               if p.is_file()) if media.is_dir() else 0)
            entries.append((path.name, db_bytes, media_bytes))
    return entries


def prune(root: Path, keep: int) -> list[str]:
    removed = []
    for path, _db, _media in list_backups(root)[keep:]:
        shutil.rmtree(root / path, ignore_errors=True)
        removed.append(path)
    return removed


def verify(dest: Path) -> dict:
    dest = Path(dest)
    if not (dest / "aab.db").exists():
        raise SystemExit(f"not a backup: no aab.db in {dest}")
    conn = sqlite3.connect(f"file:{dest / 'aab.db'}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise SystemExit(f"integrity check failed in {dest}: {integrity}")
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise SystemExit(
                f"foreign key violations in {dest}: {len(violations)} rows affected")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in TABLES_TO_COUNT if t in tables}
        result = {"ok": True, "integrity": integrity, "counts": counts}
        print(f"verify: ok ({dest.name})")
        for table, count in sorted(counts.items()):
            print(f"  {table}: {count}")
        return result
    finally:
        conn.close()


def restore(dest: Path, settings: Settings) -> None:
    """Copy the backup over the live database and media tree (caller stops services)."""
    dest = Path(dest)
    if not (dest / "aab.db").exists():
        raise SystemExit(f"not a backup: no aab.db in {dest}")
    verify(dest)
    target_db = db_path(settings)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    # Drop WAL sidecars so the restored DB opens on the WAL checkpoint it had at backup time.
    for suffix in ("-wal", "-shm"):
        Path(f"{target_db}{suffix}").unlink(missing_ok=True)
    shutil.copyfile(dest / "aab.db", target_db)
    if (dest / "media").is_dir():
        if settings.media_dir.is_dir():
            shutil.rmtree(settings.media_dir)
        shutil.copytree(dest / "media", settings.media_dir, symlinks=True)
    print(f"restored: {dest} -> {target_db} + {settings.media_dir}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up / inspect / restore Open Audio Book data.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_make = sub.add_parser("make", help="create a timestamped backup")
    p_make.add_argument("--keep", type=int, default=None,
                        help="prune to the newest N backups (AAB_BACKUP_KEEP default: 7)")
    p_make.add_argument("--dest", type=Path, default=None)

    sub.add_parser("list", help="list backups (newest first)")

    p_verify = sub.add_parser("verify", help="verify backup integrity + row counts")
    p_verify.add_argument("dir", type=Path)

    p_restore = sub.add_parser("restore", help="copy a backup back into the live tree")
    p_restore.add_argument("dir", type=Path)

    args = parser.parse_args(argv)
    settings = Settings.load()
    root = backup_root(settings)

    if args.command == "make":
        keep = args.keep if args.keep is not None else int(os.environ.get("AAB_BACKUP_KEEP", "7"))
        make_backup(settings, args.dest, keep=keep)
    elif args.command == "list":
        for name, db_bytes, media_bytes in list_backups(root):
            print(f"{name}  db={db_bytes}B  media={media_bytes}B")
        if not list_backups(root):
            print(f"no backups in {root}")
    elif args.command == "verify":
        verify(args.dir)
    elif args.command == "restore":
        restore(args.dir, settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
