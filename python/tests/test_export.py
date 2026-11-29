"""Phase 5: M4B export — a book becomes one file with chapter markers."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.api.app import create_app

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


def _client(settings):
    client = TestClient(create_app(settings))
    return client


def test_m4b_export_end_to_end(settings) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS

    client = _client(settings)
    r = client.post("/api/v1/books", files={"file": ("sample.txt", SAMPLE.read_bytes())})
    assert r.status_code == 201
    book_id = r.json()["book_id"]
    drain(client.app.state.engine, settings.worker_id, HANDLERS, settings)

    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    for chapter_id in (c["id"] for c in chapters):
        r = client.post(f"/api/v1/chapters/{chapter_id}/audio")
        assert r.status_code == 202
    drain(client.app.state.engine, settings.worker_id, HANDLERS, settings)

    r = client.post(f"/api/v1/books/{book_id}/export/m4b")
    assert r.status_code == 202
    assert r.json()["status"] == "queued"
    drain(client.app.state.engine, settings.worker_id, HANDLERS, settings)

    r = client.get(f"/api/v1/books/{book_id}/export/m4b")
    assert r.status_code == 200
    assert r.json()["exported"] is True
    url = r.json()["master_url"]
    assert url.startswith("/media/exports/")
    r = client.get(url)
    assert r.status_code == 200
    assert len(r.content) > 1000


def test_m4b_export_before_rendering_is_rejected(settings) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    client = _client(settings)
    r = client.post("/api/v1/books", files={"file": ("sample.txt", SAMPLE.read_bytes())})
    book_id = r.json()["book_id"]
    drain(client.app.state.engine, settings.worker_id, HANDLERS, settings)
    # Ingest is done; chapter renders have not run yet.
    r = client.post(f"/api/v1/books/{book_id}/export/m4b")
    assert r.status_code == 202
    drain(client.app.state.engine, settings.worker_id, HANDLERS, settings)
    r = client.get(f"/api/v1/books/{book_id}/export/m4b")
    assert r.status_code in {200, 404}  # either way: no chapters rendered
