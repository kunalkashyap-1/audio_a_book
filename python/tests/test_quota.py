"""Shared-model quotas: weekly book and daily chapter allowances for normal accounts.

The rules under test: an account without its own provider gets one book per rolling week
and two chapters per rolling day; uploads/ingest count as preparing a book; a terminal
failure returns the slot; a provider of its own (or an admin) lifts the limit; and the
administrator edits the global numbers in the console.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from aab_core import utcnow
from services.api.app import create_app

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
OP_TOKEN = "opsecret"
PUBLIC_BASE = "https://93.184.216.34/v1"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET, admin_token=OP_TOKEN)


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


def op_header() -> dict:
    return {"x-admin-token": OP_TOKEN}


def admin_and_user(client: TestClient) -> tuple[dict, dict]:
    admin = register(client, "admin@example.com", admin=True)
    user = register(client, "reader@example.com")
    assert admin["user"]["role"] == "admin"
    return admin, user


def upload(client: TestClient, token: str) -> dict:
    response = client.post(
        "/api/v1/books",
        files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"rights_basis": "user_owned"}, headers=auth_header(token))
    return response


def save_provider(client: TestClient, token: str) -> None:
    response = client.put("/api/v1/me/llm/config", headers=auth_header(token), json={
        "kind": "openai_compatible", "base_url": PUBLIC_BASE, "model": "account-model",
        "api_key": "sk-account-secret-9876", "timeout_s": 30, "max_tokens": 800,
    })
    assert response.status_code == 200, response.text


def seed_chapters(client: TestClient, *, owner_id: str, count: int) -> tuple[str, list[str]]:
    with client.app.state.engine.begin() as conn:
        work = db.create_work(conn, title="Seeded", author=None, language="en",
                              rights_basis="user_owned", owner_id=owner_id)
        revision = db.create_revision(conn, work_id=work["id"],
                                      source_path="unused.txt", language="en")
        chapters = db.insert_chapters(conn, revision["id"], [
            {"title": f"Chapter {index}", "text": f"Text {index}."}
            for index in range(count)])
        for chapter in chapters:
            db.insert_segments(conn, revision["id"], chapter["id"], [
                {"kind": "narration", "text": chapter["text"], "phon": "text",
                 "speaker_kind": "unattributed"}])
    return work["id"], [chapter["id"] for chapter in chapters]


def ingest_job(client: TestClient, book_id: str) -> str:
    with client.app.state.engine.connect() as conn:
        revision = conn.execute(
            sa.select(db.revisions.c.id).where(db.revisions.c.work_id == book_id)
        ).scalar_one()
        return conn.execute(
            sa.select(db.jobs.c.id).where(db.jobs.c.target_id == revision)
        ).scalar_one()


def set_job(client: TestClient, job_id: str, **values) -> None:
    with client.app.state.engine.begin() as conn:
        conn.execute(sa.update(db.jobs).where(db.jobs.c.id == job_id).values(**values))


# ---------------------------------------------------------------- book quota

def test_shared_user_gets_one_book_per_rolling_week(auth_settings) -> None:
    client = make_client(auth_settings)
    _, user = admin_and_user(client)
    token = user["access_token"]

    assert upload(client, token).status_code == 201
    second = upload(client, token)
    assert second.status_code == 429, second.text
    body = second.json()
    assert body["code"] == "too_many_requests"
    assert body["kind"] == "book"
    assert body["resets_at"]
    assert "resets in" in body["message"]

    status = client.get("/api/v1/me/llm/config", headers=auth_header(token)).json()
    assert status["quota"]["applies"] is True
    assert status["quota"]["books_used"] == 1
    assert status["quota"]["book_limit"] == 1
    assert status["quota"]["book_resets_at"] is not None


def test_own_provider_lifts_the_shared_model_limits(auth_settings) -> None:
    client = make_client(auth_settings)
    _, user = admin_and_user(client)
    token = user["access_token"]
    save_provider(client, token)

    assert upload(client, token).status_code == 201
    assert upload(client, token).status_code == 201

    status = client.get("/api/v1/me/llm/config", headers=auth_header(token)).json()
    assert status["quota"]["applies"] is False
    assert status["quota"]["own_provider"] is True


def test_admin_and_operator_are_exempt(auth_settings) -> None:
    client = make_client(auth_settings)
    admin, _ = admin_and_user(client)
    assert upload(client, admin["access_token"]).status_code == 201
    assert upload(client, admin["access_token"]).status_code == 201
    # The operator token has no account at all, so no quota applies.
    response = client.post(
        "/api/v1/books",
        files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"rights_basis": "user_owned"}, headers=op_header())
    assert response.status_code == 201


def test_failed_ingest_returns_the_book_slot(auth_settings) -> None:
    client = make_client(auth_settings)
    _, user = admin_and_user(client)
    token = user["access_token"]

    first = upload(client, token)
    assert first.status_code == 201
    assert upload(client, token).status_code == 429

    set_job(client, ingest_job(client, first.json()["book_id"]), state="failed")
    assert upload(client, token).status_code == 201


def test_rolling_window_expiry_returns_the_book_slot(auth_settings) -> None:
    client = make_client(auth_settings)
    _, user = admin_and_user(client)
    token = user["access_token"]

    first = upload(client, token)
    assert first.status_code == 201
    set_job(client, ingest_job(client, first.json()["book_id"]),
            created_at=utcnow() - timedelta(days=8))
    assert upload(client, token).status_code == 201


# ---------------------------------------------------------------- chapter quota

def test_two_chapters_per_day_including_audio_rendering(auth_settings) -> None:
    client = make_client(auth_settings)
    admin, user = admin_and_user(client)
    _, chapters = seed_chapters(client, owner_id=user["user"]["id"], count=3)
    headers = auth_header(user["access_token"])

    for chapter_id in chapters[:2]:
        response = client.post(f"/api/v1/chapters/{chapter_id}/audio", headers=headers)
        assert response.status_code == 202, response.text

    third = client.post(f"/api/v1/chapters/{chapters[2]}/audio", headers=headers)
    assert third.status_code == 429, third.text
    assert third.json()["kind"] == "chapter"
    assert third.json()["resets_at"]

    # Re-rendering a chapter that already counts is free (distinct chapters).
    again = client.post(f"/api/v1/chapters/{chapters[0]}/audio", headers=headers)
    assert again.status_code == 202, again.text

    # The administrator is not limited.
    admin_book, admin_chapters = seed_chapters(
        client, owner_id=admin["user"]["id"], count=1)
    assert client.post(f"/api/v1/chapters/{admin_chapters[0]}/audio",
                       headers=auth_header(admin["access_token"])).status_code == 202


def test_generate_queues_only_the_remaining_chapter_allowance(auth_settings) -> None:
    client = make_client(auth_settings)
    _, user = admin_and_user(client)
    book_id, _ = seed_chapters(client, owner_id=user["user"]["id"], count=4)
    headers = auth_header(user["access_token"])

    body = client.post(f"/api/v1/books/{book_id}/generate", headers=headers).json()
    assert body["chapters"] == 4
    assert body["jobs_created"] == 2
    assert body["deferred"] == 2
    assert body["chapter_resets_at"] is not None


# ---------------------------------------------------------------- admin console

def test_admin_reads_and_sets_the_global_limits(auth_settings) -> None:
    client = make_client(auth_settings)
    admin, user = admin_and_user(client)
    upload(client, user["access_token"])

    page = client.get("/api/v1/admin/quota", headers=op_header())
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["limits"] == {"books_per_week": 1, "chapters_per_day": 2}
    reader = next(item for item in body["items"] if item["user_id"] == user["user"]["id"])
    assert reader["books_used"] == 1
    assert reader["own_provider"] is False
    assert reader["book_resets_at"] is not None

    assert client.put("/api/v1/admin/quota", headers=op_header(), json={
        "books_per_week": 3, "chapters_per_day": 5}).status_code == 200
    updated = client.get("/api/v1/admin/quota", headers=op_header()).json()
    assert updated["limits"] == {"books_per_week": 3, "chapters_per_day": 5}

    # A normal account cannot read or change the console settings.
    assert client.get("/api/v1/admin/quota",
                      headers=auth_header(user["access_token"])).status_code == 401

    with client.app.state.engine.connect() as conn:
        actions = [row[0] for row in conn.execute(
            sa.select(db.admin_audit.c.action).where(
                db.admin_audit.c.action == "quota.set")).all()]
    assert actions == ["quota.set"]
