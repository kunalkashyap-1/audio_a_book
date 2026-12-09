"""The local operator CLI assigns the admin role.

These tests exercise it end to end against a throwaway SQLite database:
promotion, idempotence, demotion and the audit trail.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import aab_db as db
from aab_core import Settings

CLI = Path(__file__).resolve().parents[2] / "scripts" / "make_admin.py"


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("AAB_HOME", str(tmp_path))
    spec = importlib.util.spec_from_file_location("make_admin", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_user(email: str = "owner@example.com", role: str = "user") -> str:
    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    db.init_db(engine)
    with engine.begin() as conn:
        return db.create_user(conn, email=email, password_hash="x", role=role)["id"]


def role_of(email: str) -> str:
    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    with engine.begin() as conn:
        return db.get_user_by_email(conn, email)["role"]


def audit_actions() -> list[dict]:
    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    with engine.begin() as conn:
        return db.list_admin_actions(conn)


def test_promotes_an_existing_account(cli) -> None:
    seed_user()
    assert cli.main(["owner@example.com"]) == 0
    assert role_of("owner@example.com") == "admin"


def test_promotion_is_idempotent_and_audited(cli) -> None:
    seed_user()
    assert cli.main(["owner@example.com"]) == 0
    assert cli.main(["owner@example.com"]) == 0
    assert role_of("owner@example.com") == "admin"
    actions = audit_actions()
    assert [a["action"] for a in actions] == ["user.role", "user.role"]
    assert all(a["actor"] == "local-cli" for a in actions)


def test_demote_restores_the_user_role(cli) -> None:
    seed_user(role="admin")
    assert cli.main(["--demote", "owner@example.com"]) == 0
    assert role_of("owner@example.com") == "user"


def test_unknown_email_fails_without_writing(cli) -> None:
    seed_user()
    assert cli.main(["nobody@example.com"]) == 1
    assert audit_actions() == []


def test_update_user_role_rejects_unknown_roles(cli) -> None:
    seed_user()
    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    with pytest.raises(db.InvalidInput):
        with engine.begin() as conn:
            user = db.get_user_by_email(conn, "owner@example.com")
            db.update_user_role(conn, user["id"], "superuser")
