"""Per-account narration voices, voice summaries and speech-engine warnings."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import aab_db as db
from services.api.app import create_app

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str) -> dict:
    response = client.post("/api/v1/auth/register",
                           json={"email": email, "password": "password1234"})
    assert response.status_code == 201, response.text
    return response.json()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def seed_book(client: TestClient, owner_id: str) -> dict:
    """A voiced book with one narration decision and a global override."""
    with client.app.state.engine.begin() as conn:
        work = db.create_work(conn, title="Voiced Book", author="Someone",
                              language="en", rights_basis="user_owned",
                              owner_id=owner_id)
        revision = db.create_revision(conn, work_id=work["id"],
                                      source_path="unused.txt", language="en")
        chapters = db.insert_chapters(conn, revision["id"], [
            {"title": "One", "text": "I knew it."},
            {"title": "Two", "text": "She nodded."},
        ])
        characters = db.insert_characters(conn, work["id"], [
            {"name": "Addie"}, {"name": "Jay"}])
        db.ensure_voices(conn, work["id"], "old-engine", ["base", "voice_a"],
                         language="en")
        db.save_chapter_narration_voice(
            conn, chapters[0]["id"], content_hash="c1", cast_hash="cast",
            prompt_version="p1", route_stamp="route", mode="first_person",
            character_id=characters[0]["id"], confidence=0.9, state="bound")
        db.set_narration_override(conn, work["id"], 0, characters[1]["id"])
    return {"work": work, "chapters": chapters, "characters": characters}


def test_user_override_wins_then_falls_back_to_global(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    reader = register(client, "reader@example.com")
    headers = auth_header(reader["access_token"])
    seeded = seed_book(client, reader["user"]["id"])
    work_id = seeded["work"]["id"]
    addie, jay = seeded["characters"]

    # Book detail starts on the operator's global override.
    detail = client.get(f"/api/v1/books/{work_id}", headers=headers).json()
    chapter = detail["chapters"][0]
    assert chapter["narration_override_source"] == "global"
    assert chapter["narration_override_character"] == "Jay"

    # The account picks Addie; only its own view changes.
    saved = client.put(
        f"/api/v1/me/books/{work_id}/chapters/0/narration", headers=headers,
        json={"character_id": addie["id"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["source"] == "user"
    chapter = client.get(f"/api/v1/books/{work_id}", headers=headers).json()["chapters"][0]
    assert chapter["narration_override_source"] == "user"
    assert chapter["narration_override_character"] == "Addie"

    # Clearing it reveals the global entry again.
    cleared = client.delete(
        f"/api/v1/me/books/{work_id}/chapters/0/narration", headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["source"] == "global"
    chapter = client.get(f"/api/v1/books/{work_id}", headers=headers).json()["chapters"][0]
    assert chapter["narration_override_character"] == "Jay"

    # A voice outside the book's cast is rejected.
    bad = client.put(
        f"/api/v1/me/books/{work_id}/chapters/0/narration", headers=headers,
        json={"character_id": "chr_missing"})
    assert bad.status_code == 422


def test_another_account_cannot_change_the_voice(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    owner = register(client, "owner@example.com")
    other = register(client, "other@example.com")
    seeded = seed_book(client, owner["user"]["id"])
    response = client.put(
        f"/api/v1/me/books/{seeded['work']['id']}/chapters/0/narration",
        headers=auth_header(other["access_token"]),
        json={"character_id": seeded["characters"][0]["id"]})
    assert response.status_code == 404


def test_my_books_summarises_voices_and_the_engine_change(auth_settings) -> None:
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    reader = register(client, "reader@example.com")
    headers = auth_header(reader["access_token"])
    seeded = seed_book(client, reader["user"]["id"])

    client.put(f"/api/v1/me/books/{seeded['work']['id']}/chapters/0/narration",
               headers=headers, json={"character_id": seeded["characters"][0]["id"]})
    book = client.get("/api/v1/me/books", headers=headers).json()["items"][0]
    assert book["engine_mismatch"] is True
    assert book["voice_model_family"] == "old-engine"
    assert book["active_model_family"] and book["active_model_family"] != "old-engine"
    assert set(book["voices"]) == {"Addie", "Jay", "Base voice"}
    assert book["narration_mode"] == "first_person"
    assert book["narration_character"] == "Addie"
    assert book["user_narration_overrides"] == 1
