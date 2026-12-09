"""Live activity feed: per-account scoping, cursor polling, SSE framing."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import aab_db as db
import sqlalchemy as sa
from services.api.app import create_app

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str, *, admin: bool = False) -> dict:
    response = client.post("/api/v1/auth/register",
                           json={"email": email, "password": "password1234"})
    assert response.status_code == 201, response.text
    body = response.json()
    if admin:
        # No HTTP route grants admin: promote out of band, then sign in again.
        with client.app.state.engine.begin() as conn:
            user = db.get_user_by_email(conn, email)
            conn.execute(sa.text("UPDATE users SET role='admin' WHERE id=:id"), {"id": user["id"]})
        login = client.post("/api/v1/auth/login",
                            json={"email": email, "password": "password1234"})
        assert login.status_code == 200, login.text
        body = login.json()
    return body


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def queue(client: TestClient, *, requested_by: str | None, key: str,
          error: dict | None = None) -> None:
    with client.app.state.engine.begin() as conn:
        db.enqueue(conn, kind="ingest.revision", target_type="revision",
                   target_id=f"rev_{key}", idempotency_key=f"test:{key}",
                   requested_by=requested_by)
        if error is not None:
            job_id = conn.execute(
                db.jobs.select().where(db.jobs.c.idempotency_key == f"test:{key}")
            ).mappings().one()["id"]
            conn.execute(db.jobs.update().where(db.jobs.c.id == job_id)
                         .values(state="failed", error=error))


def test_poll_returns_only_the_callers_events(auth_settings) -> None:
    client = make_client(auth_settings)
    admin = register(client, "admin@example.com", admin=True)
    reader = register(client, "reader@example.com")
    other = register(client, "other@example.com")
    queue(client, requested_by=reader["user"]["id"], key="reader")
    queue(client, requested_by=other["user"]["id"], key="other")

    batch = client.get("/api/v1/events/poll",
                       headers=auth_header(reader["access_token"])).json()
    assert [event["target_id"] for event in batch["events"]] == ["rev_reader"]
    assert batch["events"][0]["state"] == "queued"
    cursor = batch["cursor"]

    # The cursor means nothing is delivered twice.
    again = client.get(f"/api/v1/events/poll?since={cursor}",
                       headers=auth_header(reader["access_token"])).json()
    assert again["events"] == []

    # The administrator sees every account's activity.
    everything = client.get("/api/v1/events/poll",
                            headers=auth_header(admin["access_token"])).json()
    assert {event["target_id"] for event in everything["events"]} == {
        "rev_reader", "rev_other"}


def test_poll_requires_a_caller(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.get("/api/v1/events/poll").status_code == 401


def test_failures_are_friendly_for_users_and_raw_for_admins(auth_settings) -> None:
    client = make_client(auth_settings)
    admin = register(client, "admin@example.com", admin=True)
    reader = register(client, "reader@example.com")
    queue(client, requested_by=reader["user"]["id"], key="broken",
          error={"code": "worker_crash", "message": "CUDA out of memory at line 42"})

    mine = client.get("/api/v1/events/poll",
                      headers=auth_header(reader["access_token"])).json()
    assert mine["events"][0]["error"] == (
        "This book couldn't be prepared. Try again or use another file.")
    assert "CUDA" not in str(mine)

    operator = client.get("/api/v1/events/poll",
                          headers=auth_header(admin["access_token"]))
    assert operator.status_code == 200
    assert "CUDA" in operator.json()["events"][0]["error"]


def test_sse_stream_frames_events(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    reader = register(client, "reader@example.com")
    queue(client, requested_by=reader["user"]["id"], key="stream")

    with client.stream("GET", "/api/v1/events",
                       headers=auth_header(reader["access_token"])) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        # no-transform keeps proxies (the Next.js server) from gzip-buffering frames.
        assert response.headers["cache-control"] == "no-cache, no-transform"
        seen: list[str] = []
        for line in response.iter_lines():
            if line:
                seen.append(line)
            if any(entry.startswith("data:") for entry in seen):
                break
    assert seen[0] == "retry: 3000"
    assert "event: job" in seen
    data = next(entry for entry in seen if entry.startswith("data:"))
    assert "rev_stream" in data
