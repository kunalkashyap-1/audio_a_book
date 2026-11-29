"""Auth hardening: audits on register/login/refresh/logout, password policy, lockout."""

from __future__ import annotations

import dataclasses

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from services.api.app import create_app


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret="a" * 32)


def _actions(engine) -> list[str]:
    with engine.connect() as conn:
        return [row[0] for row in conn.execute(
            sa.select(db.admin_audit.c.action)
            .order_by(db.admin_audit.c.created_at.desc())).all()]


def test_register_login_refresh_logout_audited(auth_settings) -> None:
    client = make_client(auth_settings)
    engine = client.app.state.engine

    r = client.post("/api/v1/auth/register",
                    json={"email": "audit@example.com", "password": "password1234"})
    assert r.status_code == 201, r.text
    assert "user.register" in _actions(engine)

    r = client.post("/api/v1/auth/login",
                    json={"email": "audit@example.com", "password": "password1234"})
    assert r.status_code == 200
    assert "user.login" in _actions(engine)

    client.cookies.set("aab_refresh", r.cookies["aab_refresh"])
    r = client.post("/api/v1/auth/refresh")
    assert r.status_code == 200
    assert "user.refresh" in _actions(engine)

    # Logout with the rotated token (the jar holds both the old and new cookie).
    r = client.post("/api/v1/auth/logout",
                    cookies={"aab_refresh": r.cookies["aab_refresh"]})
    assert r.status_code == 204
    assert "user.logout" in _actions(engine)


def test_password_policy_enforced(auth_settings) -> None:
    client = make_client(auth_settings)
    r = client.post("/api/v1/auth/register",
                    json={"email": "shortpw@example.com", "password": "short"})
    assert r.status_code == 422
    assert r.json()["code"] == "invalid_input"


def test_login_lockout_after_repeated_failures(auth_settings) -> None:
    client = make_client(auth_settings)
    client.post("/api/v1/auth/register",
                json={"email": "lock@example.com", "password": "password1234"})
    for _ in range(5):
        r = client.post("/api/v1/auth/login",
                        json={"email": "lock@example.com", "password": "wrongpass"})
        assert r.status_code == 401
    r = client.post("/api/v1/auth/login",
                    json={"email": "lock@example.com", "password": "password1234"})
    assert r.status_code == 429
    assert r.json()["code"] == "too_many_requests"


def test_first_registered_user_is_admin(auth_settings) -> None:
    """A fresh instance bootstraps its operator from the first sign-up."""
    client = make_client(auth_settings)
    first = client.post("/api/v1/auth/register",
                        json={"email": "owner@example.com", "password": "password1234"})
    assert first.status_code == 201, first.text
    assert first.json()["user"]["role"] == "admin"

    second = client.post("/api/v1/auth/register",
                         json={"email": "reader@example.com", "password": "password1234"})
    assert second.status_code == 201, second.text
    assert second.json()["user"]["role"] == "user"
