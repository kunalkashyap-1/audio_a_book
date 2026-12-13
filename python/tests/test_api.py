"""HTTP API contract tests.

These lock the behavior the restructure had to preserve: upload → ingest → 202 → 200
manifest → range delivery, the error envelope, the privacy predicate, and both API prefixes.
The worker is driven in-process with ``aab_jobs.drain``; speech is the fake provider.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from aab_jobs import drain
from services.api.app import create_app
from services.worker.worker.main import HANDLERS

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def run_jobs(client: TestClient) -> None:
    state = client.app.state
    drain(state.engine, "w_test", HANDLERS, state.settings)


def upload(client: TestClient, *, title: str = "Smoke Book",
           rights: str = "public_domain_us", headers: dict | None = None) -> dict:
    response = client.post(
        "/api/v1/books",
        files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
        data={"title": title, "rights_basis": rights},
        headers=headers or {},
    )
    assert response.status_code == 201, response.text
    return response.json()


def first_chapter(client: TestClient, book_id: str,
                  headers: dict | None = None) -> str:
    detail = client.get(f"/api/v1/books/{book_id}", headers=headers or {}).json()
    return detail["chapters"][0]["id"]


def render_chapter(client: TestClient, chapter_id: str,
                   headers: dict | None = None) -> None:
    response = client.post(f"/api/v1/chapters/{chapter_id}/audio", headers=headers or {})
    assert response.status_code == 202, response.text
    run_jobs(client)


def upload_job_id(client: TestClient, book_id: str) -> str:
    with client.app.state.engine.connect() as conn:
        revision = conn.execute(
            sa.select(db.revisions.c.id).where(db.revisions.c.work_id == book_id)
            .order_by(db.revisions.c.created_at.desc()).limit(1)
        ).scalar_one()
        job = conn.execute(
            sa.select(db.jobs.c.id).where(db.jobs.c.target_id == revision)
            .order_by(db.jobs.c.created_at.desc()).limit(1)
        ).scalar_one()
    return job


# ---------------------------------------------------------------- meta

def test_health_open_instance(settings) -> None:
    client = make_client(settings)
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["provider"] == "fake-formant"
    assert body["speech"] == "local"
    assert body["auth_required"] is False
    assert isinstance(body["queue"], dict)


def test_legacy_alias_paths(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"


# ---------------------------------------------------------------- upload and catalogue

def test_upload_creates_book_and_ingests(settings) -> None:
    client = make_client(settings)
    result = upload(client)
    assert result["book_id"].startswith("bk_")
    assert result["revision_id"].startswith("rev_")
    assert result["job_id"].startswith("job_")

    run_jobs(client)
    detail = client.get(f"/api/v1/books/{result['book_id']}").json()
    assert detail["work"]["status"] == "ready"
    assert [c["title"] for c in detail["chapters"]] == ["Chapter I", "Chapter II"]
    assert any(member["name"] == "Base voice" for member in detail["cast"])
    assert {c["status"] for c in detail["chapters"]} == {"not_started"}
    assert {"id", "ordinal", "title", "word_count", "pov_label", "status", "progress",
            "total", "rendering", "audio_stale", "narration_mode", "narration_state",
            "narration_character", "narration_confidence",
            "narration_override_character_id",
            "narration_override_character", "narration_override_source"} == set(detail["chapters"][0])


def test_v1_catalogue_is_paginated_legacy_is_bare(settings) -> None:
    client = make_client(settings)
    upload(client, title="Book A")
    upload(client, title="Book B")

    page = client.get("/api/v1/books?limit=1&offset=1").json()
    assert page["total"] == 2
    assert page["limit"] == 1
    assert page["offset"] == 1
    assert len(page["items"]) == 1
    assert {"id", "title", "author", "language", "status", "chapters",
            "rights_basis", "word_count", "description", "cover_url",
            "series_id", "series_title", "series_position", "created_at",
            "mine"} == \
        set(page["items"][0])

    legacy = client.get("/api/books").json()
    assert isinstance(legacy, list) and len(legacy) == 2
    assert {"id", "title", "author", "language", "status", "chapters",
            "rights_basis", "word_count", "description", "cover_url",
            "series_id", "series_title", "series_position", "created_at",
            "mine"} == \
        set(legacy[0])
    assert {b["title"] for b in legacy} == {"Book A", "Book B"}


def test_upload_rejects_unsupported_format_with_envelope(settings) -> None:
    client = make_client(settings)
    response = client.post(
        "/api/v1/books",
        files={"file": ("book.mobi", b"MZ....", "application/x-mobipocket")},
        data={"title": "Nope"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_input"
    assert "mobi" in body["message"].lower()


def test_pdf_and_docx_uploads_accepted_at_upload_time(settings) -> None:
    client = make_client(settings)
    r1 = client.post(
        "/api/v1/books",
        files={"file": ("book.pdf", b"%PDF-1.7 fake", "application/pdf")},
        data={"title": "PDF"},
    )
    assert r1.status_code == 201, r1.text
    r2 = client.post(
        "/api/v1/books",
        files={"file": ("book.docx", b"PK\x03\x04word", "application/zip")},
        data={"title": "DOCX"},
    )
    assert r2.status_code == 201, r2.text


def test_presigned_upload_flow(token_settings) -> None:
    client = make_client(token_settings)
    admin = {"x-admin-token": "secret"}
    r = client.post("/api/v1/books/presign", headers=admin,
                    data={"filename": "sample.txt", "title": "Presigned Book"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["book_id"].startswith("bk_")
    assert body["upload_url"].startswith("/media/uploads/")
    assert body["upload_token"]
    assert body["expires_at"]

    r2 = client.put(f"{body['upload_url']}?token={body['upload_token']}",
                    files={"file": ("sample.txt", SAMPLE.read_bytes())})
    assert r2.status_code == 202, r2.text

    run_jobs(client)
    detail = client.get(f"/api/v1/books/{body['book_id']}", headers=admin).json()
    assert detail["work"]["status"] == "ready"


def test_presigned_upload_rejects_bad_token(token_settings) -> None:
    client = make_client(token_settings)
    r = client.post("/api/v1/books/presign",
                    headers={"x-admin-token": "secret"},
                    data={"filename": "sample.txt"})
    assert r.status_code == 201
    body = r.json()
    r2 = client.put(f"{body['upload_url']}?token=wrong-token",
                    files={"file": ("sample.txt", b"anything")})
    assert r2.status_code == 404


def test_presigned_upload_requires_secret(settings) -> None:
    client = make_client(settings)  # open instance: no token, no JWT secret
    r = client.post("/api/v1/books/presign", data={"filename": "sample.txt"})
    # Forbidden is 404 by design: it never confirms what exists.
    assert r.status_code == 404
    assert r.json()["code"] == "forbidden"
    assert r.json()["message"] == "Uploads are not available on this server."


def test_upload_rejects_oversize(settings) -> None:
    client = make_client(settings)
    big = b"x" * (30 * 1024 * 1024 + 1)
    response = client.post(
        "/api/v1/books",
        files={"file": ("big.txt", big, "text/plain")},
        data={"title": "Big"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"


def test_empty_upload_fails_ingest_visibly(settings) -> None:
    client = make_client(settings)
    result = client.post(
        "/api/v1/books",
        files={"file": ("empty.txt", b"   \n\n  ", "text/plain")},
        data={"title": "Empty"},
    )
    assert result.status_code == 201
    book_id = result.json()["book_id"]

    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert detail["work"]["status"] == "failed"
    assert detail["chapters"] == []

    job = client.get(f"/api/v1/jobs/{upload_job_id(client, book_id)}").json()
    assert job["state"] == "failed"
    assert job["error"]["code"] == "invalid_input"


def test_upload_rejects_no_file(settings) -> None:
    client = make_client(settings)
    response = client.post("/api/v1/books", data={"title": "No file"})
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


# ---------------------------------------------------------------- render flow

def test_request_render_poll_render_download(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)

    first = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert first.status_code == 202
    assert first.json()["status"] == "queued"

    run_jobs(client)

    # A second request for a ready chapter re-renders nothing and reports readiness.
    again = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert again.status_code == 202
    assert again.json()["status"] == "ready"

    manifest_response = client.get(f"/api/v1/chapters/{chapter_id}/audio")
    assert manifest_response.status_code == 200
    manifest = manifest_response.json()
    assert manifest["complete"] is True
    assert manifest["segment_count"] == manifest["rendered_count"] > 0
    assert manifest["master_url"].startswith("/media/")
    assert all(s["render_key"].startswith("rk1:") for s in manifest["segments"])
    assert {"Elizabeth", "Darcy"} <= {s["speaker"] for s in manifest["segments"]}


def test_force_render_is_gated_by_the_voice_hash(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book_id}").json()
    chapter_id = detail["chapters"][0]["id"]
    character = next(member for member in detail["cast"]
                     if member["character_id"] and member["name"] == "Elizabeth")

    client.post(f"/api/v1/chapters/{chapter_id}/audio")
    run_jobs(client)
    first = client.post(f"/api/v1/chapters/{chapter_id}/audio", json={"force": True})
    assert first.status_code == 202
    assert first.json()["forced"] is False
    assert first.json()["render_generation"] == 1

    with client.app.state.engine.begin() as conn:
        db.assign_narration_speaker(conn, chapter_id, character["character_id"])

    changed = client.post(f"/api/v1/chapters/{chapter_id}/audio",
                          json={"force": True, "reason": "voice changed"})
    assert changed.status_code == 202
    assert changed.json()["forced"] is True
    assert changed.json()["render_generation"] == 2
    run_jobs(client)

    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio").json()
    assert manifest["render_generation"] == 2
    assert "master-g2" in manifest["master_url"]
    assert manifest["voice_hash"]

    # The replacement is now current: another force is a no-op.
    again = client.post(f"/api/v1/chapters/{chapter_id}/audio", json={"force": True})
    assert again.status_code == 202
    assert again.json()["forced"] is False
    assert again.json()["render_generation"] == 2

    with client.app.state.engine.connect() as conn:
        audit = conn.execute(
            db.admin_audit.select()
            .where(db.admin_audit.c.action == "chapter.rerender")
        ).mappings().all()
    assert len(audit) == 1


def test_explicit_rebuild_replaces_ready_audio_with_unchanged_voices(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)

    client.post(f"/api/v1/chapters/{chapter_id}/audio")
    run_jobs(client)

    # force alone is a no-op: nothing about the voices changed.
    noop = client.post(f"/api/v1/chapters/{chapter_id}/audio", json={"force": True})
    assert noop.json()["forced"] is False
    assert noop.json()["render_generation"] == 1

    rebuilt = client.post(f"/api/v1/chapters/{chapter_id}/audio",
                          json={"rebuild": True, "reason": "bad master"})
    assert rebuilt.status_code == 202
    assert rebuilt.json()["forced"] is True
    assert rebuilt.json()["render_generation"] == 2

    # A live job owns the render set: a second rebuild does not fork a generation.
    while_live = client.post(f"/api/v1/chapters/{chapter_id}/audio", json={"rebuild": True})
    assert while_live.status_code == 202
    assert while_live.json()["render_generation"] == 2

    run_jobs(client)
    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio").json()
    assert "master-g2" in manifest["master_url"]


def test_pending_chapter_returns_202(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    second = client.get(f"/api/v1/books/{book_id}").json()["chapters"][1]["id"]

    pending = client.get(f"/api/v1/chapters/{second}/audio")
    assert pending.status_code == 202
    body = pending.json()
    assert body["status"] == "not_started"
    assert body["progress"] == 0


def test_failed_render_surfaces_the_job_error_and_requeues(settings) -> None:
    """A failed render must not look like a slow one.

    Clients used to poll a chapter whose worker had already stopped until their own
    timeout, because the pending payload only carried the render-set status. The job
    state and message now travel with it, and requesting the chapter again requeues it.
    """
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)

    queued = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert queued.status_code == 202
    job_id = queued.json()["job_id"]

    with client.app.state.engine.begin() as conn:
        db.fail_job(conn, job_id, code="provider_unavailable",
                    message="no speech engine configured", retryable=False)

    failed = client.get(f"/api/v1/chapters/{chapter_id}/audio")
    assert failed.status_code == 202
    body = failed.json()
    assert body["status"] == "failed"
    assert body["job_state"] == "failed"
    assert body["job_error"] == "no speech engine configured"

    retry = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert retry.status_code == 202
    assert retry.json()["status"] == "queued"
    run_jobs(client)
    assert client.get(f"/api/v1/chapters/{chapter_id}/audio").status_code == 200


def test_unsupported_language_is_explained_to_listeners(settings) -> None:
    """Only an actionable language failure bypasses the generic message."""
    from services.api.services import audio as audio_service

    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)
    job_id = client.post(f"/api/v1/chapters/{chapter_id}/audio").json()["job_id"]
    with client.app.state.engine.begin() as conn:
        db.fail_job(conn, job_id, code="unsupported_language",
                    message="No configured speech engine can narrate 'sa'.",
                    retryable=False)

    _, body = audio_service.render_status(
        settings, client.app.state.engine, chapter_id, admin=False)
    assert body["job_error"] == "No configured speech engine can narrate 'sa'."

    with client.app.state.engine.begin() as conn:
        db.fail_job(conn, job_id, code="provider_unavailable",
                    message="no speech engine configured", retryable=False)
    _, body = audio_service.render_status(
        settings, client.app.state.engine, chapter_id, admin=False)
    assert "no speech engine configured" not in body["job_error"]


def test_audio_delivery_with_ranges(settings, monkeypatch) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)
    render_chapter(client, chapter_id)

    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio").json()
    url = manifest["master_url"]

    full = client.get(url)
    assert full.status_code == 200
    assert len(full.content) > 1000
    size = len(full.content)

    partial = client.get(url, headers={"Range": "bytes=1000-2999"})
    assert partial.status_code == 206
    assert partial.headers["content-range"] == f"bytes 1000-2999/{size}"
    assert len(partial.content) == 2000

    # An open-ended range is what a media element sends. It must be capped and streamed,
    # not turned into a response for the whole rest of the file.
    monkeypatch.setattr("services.api.services.media.MAX_RANGE_BYTES", 1000)
    monkeypatch.setattr("services.api.services.media.FIRST_RANGE_BYTES", 1000)
    open_ended = client.get(url, headers={"Range": "bytes=0-"})
    assert open_ended.status_code == 206
    assert open_ended.headers["content-range"] == f"bytes 0-999/{size}"
    assert len(open_ended.content) == 1000

    tail = client.get(url, headers={"Range": "bytes=1000-"})
    assert tail.status_code == 206
    assert tail.headers["content-range"] == f"bytes 1000-1999/{size}"
    assert len(tail.content) == 1000

    suffix = client.get(url, headers={"Range": "bytes=-512"})
    assert suffix.status_code == 206
    assert suffix.headers["content-range"] == f"bytes {size - 512}-{size - 1}/{size}"
    assert suffix.content == full.content[-512:]

    bad = client.get(url, headers={"Range": f"bytes={size + 1000}-"})
    assert bad.status_code == 416
    assert bad.json()["code"] == "range_not_satisfiable"


def test_audio_manifest_lite_and_etag(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)
    render_chapter(client, chapter_id)

    full = client.get(f"/api/v1/chapters/{chapter_id}/audio")
    assert full.status_code == 200
    assert full.json()["segments"]
    etag = full.headers["etag"]
    assert etag

    cached = client.get(f"/api/v1/chapters/{chapter_id}/audio",
                        headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""

    lite = client.get(f"/api/v1/chapters/{chapter_id}/audio?lite=1")
    assert lite.status_code == 200
    body = lite.json()
    assert body["master_url"].startswith("/media/")
    assert body["segment_count"] > 0
    assert "segments" not in body
    assert lite.headers["etag"] != etag

    cached_lite = client.get(f"/api/v1/chapters/{chapter_id}/audio?lite=1",
                             headers={"If-None-Match": lite.headers["etag"]})
    assert cached_lite.status_code == 304
    assert cached_lite.content == b""


def test_unknown_chapter_is_404_on_both_verbs(settings) -> None:
    client = make_client(settings)
    assert client.post("/api/v1/chapters/ch_does_not_exist/audio").status_code == 404
    assert client.get("/api/v1/chapters/ch_does_not_exist/audio").status_code == 404


def test_unknown_book_and_job_are_404(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/v1/books/bk_missing").status_code == 404
    assert client.get("/api/v1/jobs/job_missing").status_code == 404


def test_generate_book_enqueues_every_chapter(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)

    response = client.post(f"/api/v1/books/{book_id}/generate")
    assert response.status_code == 202
    body = response.json()
    assert body["chapters"] == 2
    assert body["jobs_created"] == 2

    # Idempotent: a second generate creates no new jobs.
    again = client.post(f"/api/v1/books/{book_id}/generate").json()
    assert again["jobs_created"] == 0

    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert {c["status"] for c in detail["chapters"]} == {"ready"}


def _drop_chapter_body(client: TestClient, chapter_id: str, *, status: str = "parsing") -> None:
    """Mimic progressive ingest: chapter row exists, body not stored yet."""
    with client.app.state.engine.begin() as conn:
        revision_id = conn.execute(
            sa.select(db.chapters.c.revision_id).where(db.chapters.c.id == chapter_id)
        ).scalar_one()
        segment_ids = sa.select(db.narration_segments.c.id).where(
            db.narration_segments.c.chapter_id == chapter_id)
        conn.execute(sa.delete(db.performance_directives).where(
            db.performance_directives.c.segment_id.in_(segment_ids)))
        conn.execute(sa.delete(db.narration_segments).where(
            db.narration_segments.c.chapter_id == chapter_id))
        conn.execute(sa.delete(db.blocks).where(db.blocks.c.chapter_id == chapter_id))
        db.set_revision_status(conn, revision_id, status)


def test_book_detail_surfaces_chapters_while_parsing(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    _drop_chapter_body(client, chapters[1]["id"])

    detail = client.get(f"/api/v1/books/{book_id}").json()
    by_id = {chapter["id"]: chapter for chapter in detail["chapters"]}
    assert by_id[chapters[0]["id"]]["status"] == "not_started"
    assert by_id[chapters[1]["id"]]["status"] == "processing"

    # A chapter whose body has not streamed in yet answers 409, not a worker failure.
    response = client.post(f"/api/v1/chapters/{chapters[1]['id']}/audio")
    assert response.status_code == 409
    assert response.json()["code"] == "conflict"
    assert "still being processed" in response.json()["message"]


def test_book_detail_flags_fallback_voices(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    assert client.get(f"/api/v1/books/{book_id}").json()["needs_attention"] is True

    # Without a model, every voice is a deterministic fallback. Marking all decisions
    # verified must clear the flag; no book-specific state is involved.
    with client.app.state.engine.begin() as conn:
        for table in (db.voice_profiles, db.characters):
            rows = conn.execute(sa.select(table.c.id, table.c.persona).where(
                table.c.work_id == book_id)).mappings().all()
            for row in rows:
                persona = dict(row["persona"] or {})
                persona["verified_by"] = "llm"
                conn.execute(sa.update(table).where(table.c.id == row["id"]).values(
                    persona=persona))
    assert client.get(f"/api/v1/books/{book_id}").json()["needs_attention"] is False


def test_chapter_narration_override_roundtrip(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book_id}").json()
    chapter_id = detail["chapters"][0]["id"]
    cast = [member for member in detail["cast"] if member["character_id"]]
    assert cast
    character_id = cast[0]["character_id"]

    response = client.put(f"/api/v1/admin/chapters/{chapter_id}/narration",
                          json={"character_id": character_id, "reason": "POV fix"})
    assert response.status_code == 200, response.text
    assert response.json()["override_character_id"] == character_id
    assert response.json()["cleared"] is False

    def chapter() -> dict:
        rows = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
        return next(row for row in rows if row["id"] == chapter_id)

    assert chapter()["narration_override_character_id"] == character_id
    assert chapter()["narration_override_character"] == cast[0]["name"]

    cleared = client.put(f"/api/v1/admin/chapters/{chapter_id}/narration",
                         json={"character_id": None, "reason": "restore auto"})
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True
    assert chapter()["narration_override_character_id"] is None

    missing = client.put(f"/api/v1/admin/chapters/{chapter_id}/narration",
                         json={"character_id": "chr_missing", "reason": "bad id"})
    assert missing.status_code == 404


def test_chapter_without_segments_is_rejected_after_ingest(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    _drop_chapter_body(client, chapters[1]["id"], status="ready")

    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert {c["id"]: c["status"] for c in detail["chapters"]}[chapters[1]["id"]] == "empty"
    response = client.post(f"/api/v1/chapters/{chapters[1]['id']}/audio")
    assert response.status_code == 409
    assert "no narration segments" in response.json()["message"]


def test_generate_book_skips_chapters_still_processing(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    _drop_chapter_body(client, chapters[1]["id"])

    body = client.post(f"/api/v1/books/{book_id}/generate").json()
    assert body["chapters"] == 1
    assert body["jobs_created"] == 1
    assert body["deferred"] == 0
    assert body["chapter_resets_at"] is None


# ---------------------------------------------------------------- auth and privacy

@pytest.fixture()
def token_settings(settings):
    return dataclasses.replace(settings, admin_token="secret")


def test_token_instance_rejects_anonymous_writes(token_settings) -> None:
    client = make_client(token_settings)
    assert client.get("/api/v1/health").json()["auth_required"] is True

    no_token = client.post("/api/v1/books",
                           files={"file": ("s.txt", SAMPLE.read_bytes())})
    assert no_token.status_code == 401
    assert no_token.json()["code"] == "unauthorized"

    bad_token = client.post("/api/v1/books", headers={"x-admin-token": "nope"},
                            files={"file": ("s.txt", SAMPLE.read_bytes())})
    assert bad_token.status_code == 401

    bearer = client.post("/api/v1/books", headers={"Authorization": "Bearer secret"},
                         files={"file": ("s.txt", SAMPLE.read_bytes(), "text/plain")},
                         data={"title": "Via bearer"})
    assert bearer.status_code == 201


def test_private_work_is_invisible_to_anonymous_callers(token_settings) -> None:
    client = make_client(token_settings)
    admin = {"x-admin-token": "secret"}
    public = upload(client, title="Public Book", rights="public_domain_us", headers=admin)
    private = upload(client, title="Private Draft", rights="user_owned", headers=admin)
    run_jobs(client)

    anon_catalogue = client.get("/api/v1/books").json()
    assert [b["id"] for b in anon_catalogue["items"]] == [public["book_id"]]
    admin_catalogue = client.get("/api/v1/books", headers=admin).json()
    assert len(admin_catalogue["items"]) == 2

    assert client.get(f"/api/v1/books/{private['book_id']}").status_code == 404
    assert client.get(f"/api/v1/books/{private['book_id']}",
                      headers=admin).status_code == 200

    # Render the private chapter as admin, then check its bytes are still hidden.
    chapter_id = first_chapter(client, private["book_id"], headers=admin)
    client.post(f"/api/v1/chapters/{chapter_id}/audio", headers=admin)
    run_jobs(client)
    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio", headers=admin).json()

    assert client.get(manifest["master_url"]).status_code == 404
    assert client.get(manifest["master_url"] + "?token=wrong").status_code == 404
    assert client.get(manifest["master_url"] + "?token=secret").status_code == 200
    assert client.get(manifest["master_url"], headers=admin).status_code == 200

    # A public work's audio is playable without any token.
    public_chapter = first_chapter(client, public["book_id"], headers=admin)
    render_chapter(client, public_chapter, headers=admin)
    public_manifest = client.get(f"/api/v1/chapters/{public_chapter}/audio",
                                 headers=admin).json()
    public_media = client.get(public_manifest["master_url"])
    assert public_media.status_code == 200
    assert public_media.headers["cache-control"].startswith("private")
    assert "no-store" not in public_media.headers["cache-control"]
    ranged = client.get(public_manifest["master_url"],
                        headers={"range": "bytes=0-99"})
    assert ranged.status_code == 206
    assert ranged.headers["cache-control"].startswith("private")


def test_private_manifest_and_progress_are_hidden(token_settings) -> None:
    client = make_client(token_settings)
    admin = {"x-admin-token": "secret"}
    private = upload(client, title="Private Draft", rights="user_owned", headers=admin)
    run_jobs(client)
    chapter_id = first_chapter(client, private["book_id"], headers=admin)

    assert client.post(f"/api/v1/chapters/{chapter_id}/audio").status_code == 401
    assert client.get(f"/api/v1/chapters/{chapter_id}/audio").status_code == 404
    assert client.get(f"/api/v1/chapters/{chapter_id}/audio",
                      headers=admin).status_code == 202


def test_segments_and_uploads_are_operator_only(token_settings) -> None:
    client = make_client(token_settings)
    admin = {"x-admin-token": "secret"}
    book_id = upload(client, title="Public Book", rights="public_domain_us",
                     headers=admin)["book_id"]
    run_jobs(client)
    render_chapter(client, first_chapter(client, book_id, headers=admin), headers=admin)

    with client.app.state.engine.connect() as conn:
        row = conn.execute(
            sa.select(db.assets.c.path).where(db.assets.c.kind == "audio_segment").limit(1)
        ).scalar_one()
    segment_url = "/media/" + row
    assert client.get(segment_url).status_code == 404
    assert client.get(segment_url + "?token=secret").status_code == 200


def test_media_traversal_is_blocked(settings) -> None:
    client = make_client(settings)
    escaped = settings.media_dir.parent / "secret.txt"
    escaped.write_text("private")
    try:
        response = client.get("/media/../secret.txt")
        assert response.status_code in {404, 400}   # rejected or normalised away
    finally:
        escaped.unlink(missing_ok=True)


# ---------------------------------------------------------------- web

def test_index_serves_player(settings) -> None:
    client = make_client(settings)
    response = client.get("/")
    assert response.status_code == 200
    assert "Open Audio Book" in response.text


# ---------------------------------------------------------------- bookbrain (phase 3)

def test_phase3_bookbrain_recorded(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert detail["work"]["status"] == "ready"

    # Characters carry aliases + dialogue evidence.
    chars = client.get("/api/v1/admin/characters").json()["characters"]
    assert chars
    assert all({"id", "name", "aliases", "evidence"} <= set(c) for c in chars)

    # Segments carry attribution states; the segments endpoint exposes text hashes.
    chapter_id = detail["chapters"][0]["id"]
    with client.app.state.engine.connect() as conn:
        rows = db.chapter_segments(conn, chapter_id)
    assert rows and all(row["attribution_state"] for row in rows)
    r = client.get(f"/api/v1/chapters/{chapter_id}/segments")
    assert r.status_code == 200
    assert all(s["text_hash"] for s in r.json()["segments"])

    # Scenes and chapter summaries are recorded.
    with client.app.state.engine.connect() as conn:
        scenes = db.list_scenes(conn, chapter_id=chapter_id)
    assert scenes and all(s["start_block"] <= s["end_block"] for s in scenes)
    summary = client.get(f"/api/v1/chapters/{chapter_id}/summary").json()
    assert isinstance(summary["summary"], str) and summary["summary"]


def test_chapter_summary_endpoint(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)
    r = client.get(f"/api/v1/chapters/{chapter_id}/summary")
    assert r.status_code == 200
    assert r.json()["chapter_id"] == chapter_id
    assert r.json()["summary"]
    assert client.get("/api/v1/chapters/ch_missing/summary").status_code == 404


def test_dialogue_correction_applies_on_reprocess(settings) -> None:
    client = make_client(settings)
    book_id = upload(client)["book_id"]
    run_jobs(client)
    chapter_id = first_chapter(client, book_id)
    with client.app.state.engine.connect() as conn:
        rows = db.chapter_segments(conn, chapter_id)
    dialogue = next((r for r in rows if r["kind"] == "dialogue"
                     and r["speaker_kind"] == "character"), None)
    assert dialogue is not None

    r = client.post(f"/api/v1/admin/chapters/{chapter_id}/corrections",
                    json={"segment_text_hash": dialogue["text_hash"],
                          "speaker_name": "Corrected Speaker", "reason": "re-voice"})
    assert r.status_code == 201, r.text
    trail = client.get("/api/v1/admin/dialogue-corrections").json()["corrections"]
    assert trail[0]["speaker_name"] == "Corrected Speaker"

    # Reprocess the revision: wipe the derived rows (the overlay is the test subject)
    # and re-run ingest.
    with client.app.state.engine.begin() as conn:
        revision_id = db.get_chapter(conn, chapter_id)["revision_id"]
        work_id = db.get_revision(conn, revision_id)["work_id"]
        chapter_ids = [c["id"] for c in db.list_chapters(conn, work_id)]
        conn.execute(sa.delete(db.blocks).where(db.blocks.c.chapter_id.in_(chapter_ids)))
        conn.execute(sa.delete(db.performance_directives).where(
            db.performance_directives.c.segment_id.in_(
                sa.select(db.narration_segments.c.id)
                .where(db.narration_segments.c.chapter_id.in_(chapter_ids)))))
        conn.execute(sa.delete(db.narration_segments).where(
            db.narration_segments.c.chapter_id.in_(chapter_ids)))
        for table in (db.chapter_summaries, db.scenes):
            conn.execute(sa.delete(table).where(table.c.revision_id == revision_id))
        conn.execute(sa.delete(db.chapters).where(db.chapters.c.revision_id == revision_id))
        conn.execute(sa.update(db.jobs).where(db.jobs.c.state == "succeeded")
                     .values(state="queued"))
    run_jobs(client)

    chapter_id = client.get(f"/api/v1/books/{book_id}").json()["chapters"][0]["id"]
    with client.app.state.engine.connect() as conn:
        rows = db.chapter_segments(conn, chapter_id)
    corrected = [r for r in rows
                 if r["kind"] == "dialogue" and r["text_hash"] == dialogue["text_hash"]]
    assert corrected
    assert corrected[0]["speaker_kind"] == "character"
    assert corrected[0]["attribution_state"] == "certain"


def test_media_budget_refuses_new_work_when_full(tmp_path) -> None:
    from aab_core import Settings, StorageFull, ensure_media_bytes

    media = tmp_path / "media"
    media.mkdir()
    (media / "chapter.wav").write_bytes(b"0" * 4096)
    generous = Settings(home=tmp_path, database_url="sqlite://", media_dir=media,
                        models_dir=tmp_path / "models", media_budget_gb=1.0)
    ensure_media_bytes(generous)  # under budget: no error
    unlimited = Settings(home=tmp_path, database_url="sqlite://", media_dir=media,
                         models_dir=tmp_path / "models", media_budget_gb=0)
    ensure_media_bytes(unlimited)  # 0 disables the check (plain docker compose)
    tight = Settings(home=tmp_path, database_url="sqlite://", media_dir=media,
                     models_dir=tmp_path / "models", media_budget_gb=1e-6)
    with pytest.raises(StorageFull) as excinfo:
        ensure_media_bytes(tight)
    assert excinfo.value.code == "storage_full"


def test_enqueued_jobs_record_requester_and_request_ip(engine) -> None:
    from aab_core import reset_request_context, set_request_context

    token = set_request_context(ip="203.0.113.7", user_agent="UnitTest/1.0")
    try:
        with engine.begin() as conn:
            job_id, _ = db.enqueue(
                conn, kind="tts.chapter", target_type="render_set",
                target_id="rs_context", idempotency_key="ctx:1",
                requested_by="usr_context")
    finally:
        reset_request_context(token)
    with engine.connect() as conn:
        job = db.get_job(conn, job_id)
    assert job["requested_by"] == "usr_context"
    assert job["request_ip"] == "203.0.113.7"
    assert job["request_user_agent"] == "UnitTest/1.0"


def test_openapi_export_is_independent_of_fastapi_upload_format() -> None:
    """CI resolves the newest FastAPI; the committed contract must not depend on it."""
    from scripts.export_openapi import _strip_binary_format

    schema = {"components": {"schemas": {"Body": {"properties": {
        "file": {"contentMediaType": "application/octet-stream",
                 "format": "binary", "title": "File", "type": "string"},
        "when": {"format": "date-time", "type": "string"},
    }}}}}
    properties = _strip_binary_format(schema)["components"]["schemas"]["Body"]["properties"]
    assert "format" not in properties["file"]
    assert properties["file"]["type"] == "string"
    assert properties["when"]["format"] == "date-time"
