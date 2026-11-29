"""Phase 5 bookmarks: per-chapter user bookmarks — set, list, update, delete."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.api.app import create_app
from services.worker.worker.main import HANDLERS
from aab_jobs import drain

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str) -> dict:
    r = client.post("/api/v1/auth/register",
                    json={"email": email, "password": "password1234"})
    assert r.status_code == 201, r.text
    return r.json()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def upload(client: TestClient, token: str) -> dict:
    r = client.post("/api/v1/books",
                    files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
                    headers=auth_header(token))
    assert r.status_code == 201, r.text
    return r.json()


def chapter_ids(client: TestClient, token: str, book_id: str) -> list[str]:
    run_jobs(client)
    r = client.get(f"/api/v1/books/{book_id}", headers=auth_header(token))
    assert r.status_code == 200
    return [c["id"] for c in r.json()["chapters"]]


def run_jobs(client: TestClient) -> None:
    state = client.app.state
    drain(state.engine, "w_test", HANDLERS, state.settings)


def test_bookmark_create_update_list_delete(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "bookmarker@example.com")
    h = auth_header(user["access_token"])
    book = upload(client, user["access_token"])
    ch1, ch2 = chapter_ids(client, user["access_token"], book["book_id"])

    r = client.post(f"/api/v1/library/bookmarks/{ch1}", headers=h,
                    json={"position_ms": 12000, "label": "bridge"})
    assert r.status_code == 200
    bm = r.json()
    assert bm["chapter_id"] == ch1
    assert bm["position_ms"] == 12000
    assert bm["label"] == "bridge"
    assert bm["id"].startswith("bmk_")

    # Update, not duplicate.
    r = client.post(f"/api/v1/library/bookmarks/{ch1}", headers=h,
                    json={"position_ms": 25000})
    assert r.status_code == 200
    assert r.json()["position_ms"] == 25000
    assert client.get("/api/v1/library/bookmarks", headers=h).json()["total"] == 1

    # Each chapter gets its own bookmark.
    client.post(f"/api/v1/library/bookmarks/{ch2}", headers=h, json={"position_ms": 5})
    assert client.get("/api/v1/library/bookmarks", headers=h).json()["total"] == 2

    # Delete by chapter.
    assert client.delete(f"/api/v1/library/bookmarks/{ch1}", headers=h).status_code == 204
    assert client.get("/api/v1/library/bookmarks", headers=h).json()["total"] == 1
    assert client.delete(f"/api/v1/library/bookmarks/{ch1}", headers=h).status_code == 404


def test_bookmarks_are_user_scoped(auth_settings) -> None:
    client = make_client(auth_settings)
    alice = register(client, "bmk_a@example.com")
    bob = register(client, "bmk_b@example.com")
    book = upload(client, alice["access_token"])
    ch = chapter_ids(client, alice["access_token"], book["book_id"])[0]

    assert client.post(f"/api/v1/library/bookmarks/{ch}",
                       headers=auth_header(alice["access_token"]),
                       json={"position_ms": 100}).status_code == 200
    assert client.get("/api/v1/library/bookmarks",
                      headers=auth_header(bob["access_token"])).json()["total"] == 0
    assert client.delete(f"/api/v1/library/bookmarks/{ch}",
                         headers=auth_header(bob["access_token"])).status_code == 404
    assert client.post(f"/api/v1/library/bookmarks/{ch}",
                       headers=auth_header(bob["access_token"]),
                       json={"position_ms": 999}).status_code == 200


def test_bookmarks_require_login(auth_settings) -> None:
    client = make_client(auth_settings)
    assert client.get("/api/v1/library/bookmarks").status_code == 401
    assert client.post("/api/v1/library/bookmarks/xyz", json={"position_ms": 0}).status_code == 401
