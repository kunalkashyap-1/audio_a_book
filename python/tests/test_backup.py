"""scripts/backup.py: make, list, verify, restore."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_backup_module():
    spec = importlib.util.spec_from_file_location("aab_backup", ROOT / "scripts" / "backup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_make_verify_restore(settings, engine, tmp_path, monkeypatch) -> None:
    from aab_core import Settings
    import aab_db as db

    backup = load_backup_module()
    with engine.begin() as conn:
        db.create_work(conn, title="Backup Book", author=None, language="en",
                       rights_basis="public_domain_us")

    monkeypatch.setenv("AAB_BACKUP_DIR", str(tmp_path / "backups"))
    dest = backup.make_backup(settings)
    assert (dest / "aab.db").exists()

    result = backup.verify(dest)
    assert result["ok"] is True
    assert result["counts"]["works"] == 1

    # Restore into a second home: the database copy round-trips.
    home2 = tmp_path / "home2"
    monkeypatch.setenv("AAB_HOME", str(home2))
    monkeypatch.delenv("AAB_DATABASE_URL", raising=False)
    settings2 = Settings.load()
    backup.restore(dest, settings2)
    with sqlite3.connect(home2 / "aab.db") as conn:
        count = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
    assert count == 1


def test_cli_make_list_verify(settings, engine, tmp_path, monkeypatch, capsys) -> None:
    backup = load_backup_module()
    monkeypatch.setenv("AAB_BACKUP_DIR", str(tmp_path / "backups"))

    assert backup.main(["make"]) == 0
    assert "backup:" in capsys.readouterr().out

    assert backup.main(["list"]) == 0
    out = capsys.readouterr().out
    assert out.count("aab-") == 1

    names = [entry[0] for entry in backup.list_backups(tmp_path / "backups")]
    assert backup.main(["verify", str(tmp_path / "backups" / names[0])]) == 0


def test_prune(tmp_path) -> None:
    backup = load_backup_module()
    for name in ["aab-20240101", "aab-20240102", "aab-20240103"]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "aab.db").write_bytes(b"x")
    removed = backup.prune(tmp_path, 1)
    assert sorted(removed) == ["aab-20240101", "aab-20240102"]
    assert [name for name, _db, _media in backup.list_backups(tmp_path)] == ["aab-20240103"]
