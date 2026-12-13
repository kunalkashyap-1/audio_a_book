"""Phase D contract tests: the admin management plane.

Admin is canonical v1 only. With no secrets configured the instance is single-operator and
admin routes are open; once auth is enabled they require the operator token or an admin
account. Every mutation must append an audit row in the same transaction.
"""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy import update

import aab_db as db
from services.api.app import create_app

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
OP_TOKEN = "opsecret"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET, admin_token=OP_TOKEN)


@pytest.fixture()
def open_settings(settings):
    return settings  # no secrets: single-operator instance


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str, *, admin: bool = False) -> dict:
    r = client.post("/api/v1/auth/register",
                    json={"email": email, "password": "password1234"})
    assert r.status_code == 201, r.text
    body = r.json()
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


def make_job(engine, *, state: str = "queued", kind: str = "ingest") -> str:
    with engine.begin() as conn:
        jid, _ = db.enqueue(conn, kind=kind, target_type="work", target_id="bk_test",
                            idempotency_key=f"admin-test-{uuid.uuid4()}")
        if state == "failed":
            db.fail_job(conn, jid, code="boom", message="boom", retryable=False)
        elif state == "running":
            assert db.claim_job(conn, "w_test") is not None
        elif state in {"dead", "cancelled"}:
            conn.execute(update(db.jobs).where(db.jobs.c.id == jid).values(state=state))
    return jid


def actions(engine) -> list[dict]:
    with engine.connect() as conn:
        return db.list_admin_actions(conn, limit=50)


def upload(client: TestClient, token: str, *, rights: str = "user_owned") -> str:
    r = client.post("/api/v1/books",
                    files={"file": ("sample.txt", SAMPLE.read_bytes(), "text/plain")},
                    data={"rights_basis": rights}, headers=auth_header(token))
    assert r.status_code == 201, r.text
    return r.json()["book_id"]


# ---------------------------------------------------------------- authorisation gate

def test_admin_gate_matrix(auth_settings) -> None:
    client = make_client(auth_settings)
    anon = client.get("/api/v1/admin/overview")
    assert anon.status_code == 401
    assert anon.json()["code"] == "unauthorized"

    first = register(client, "first@example.com")
    assert first["user"]["role"] == "user"
    assert client.get("/api/v1/admin/overview",
                      headers=auth_header(first["access_token"])).status_code == 401

    admin = register(client, "owner@example.com", admin=True)
    assert admin["user"]["role"] == "admin"
    assert client.get("/api/v1/admin/overview",
                      headers=auth_header(admin["access_token"])).status_code == 200

    user = register(client, "regular@example.com")
    assert user["user"]["role"] == "user"
    assert client.get("/api/v1/admin/overview",
                      headers=auth_header(user["access_token"])).status_code == 401
    assert client.get("/api/v1/admin/overview", headers=op_header()).status_code == 200


def test_single_operator_instance_has_open_admin(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/v1/admin/overview").status_code == 200
    assert client.get("/api/v1/admin/jobs").status_code == 200


def test_all_admin_routes_share_the_gate(auth_settings) -> None:
    client = make_client(auth_settings)
    paths = [
        ("get", "/api/v1/admin/overview"),
        ("get", "/api/v1/admin/jobs"),
        ("get", "/api/v1/admin/jobs/job_x"),
        ("post", "/api/v1/admin/jobs/job_x/retry"),
        ("post", "/api/v1/admin/jobs/job_x/cancel"),
        ("get", "/api/v1/admin/works"),
        ("patch", "/api/v1/admin/works/bk_x"),
        ("get", "/api/v1/admin/flags"),
        ("put", "/api/v1/admin/flags/k"),
        ("delete", "/api/v1/admin/flags/k"),
        ("get", "/api/v1/admin/providers"),
    ]
    for method, path in paths:
        body = {"json": {}} if method in {"post", "patch", "put"} else {}
        r = getattr(client, method)(path, **body)
        assert r.status_code == 401, (method, path, r.status_code, r.text)


# ---------------------------------------------------------------- jobs

def test_admin_job_list_filters_and_detail(settings) -> None:
    client = make_client(settings)
    engine = client.app.state.engine
    make_job(engine, state="failed", kind="ingest")
    make_job(engine, state="queued", kind="render")

    all_jobs = client.get("/api/v1/admin/jobs").json()
    assert all_jobs["total"] == 2
    assert all_jobs["limit"] == 50 and all_jobs["offset"] == 0
    assert {j["kind"] for j in all_jobs["items"]} == {"ingest", "render"}

    queued = client.get("/api/v1/admin/jobs", params={"state": "queued"}).json()
    assert queued["total"] == 1
    assert queued["items"][0]["state"] == "queued"

    kind = client.get("/api/v1/admin/jobs", params={"kind": "render"}).json()
    assert kind["total"] == 1

    page = client.get("/api/v1/admin/jobs", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2 and len(page["items"]) == 1

    jid = all_jobs["items"][0]["id"]
    detail = client.get(f"/api/v1/admin/jobs/{jid}").json()
    assert detail["job"]["id"] == jid
    assert {e["event"] for e in detail["events"]} >= {"queued"}


def test_admin_job_event_counts_and_failure_detail(settings) -> None:
    client = make_client(settings)
    engine = client.app.state.engine
    jid = make_job(engine, state="queued")
    with engine.begin() as conn:
        db.record_job_event(conn, jid, "provider_fallback",
                            {"to": {"fake": True}})
        db.record_job_event(conn, jid, "provider_fallback",
                            {"to": {"fake": True}})
        db.fail_job(conn, jid, code="invalid_text", message="unreadable text",
                    retryable=False,
                    detail={"segment_id": "seg_1", "ordinal": 4})

    page = client.get("/api/v1/admin/jobs").json()
    job = next(item for item in page["items"] if item["id"] == jid)
    assert job["event_counts"]["provider_fallback"] == 2

    detail = client.get(f"/api/v1/admin/jobs/{jid}").json()
    assert detail["job"]["event_counts"]["provider_fallback"] == 2
    failed = next(e for e in detail["events"] if e["event"] == "failed")
    assert failed["detail"]["code"] == "invalid_text"
    assert failed["detail"]["retryable"] is False
    assert failed["detail"]["attempt"] == 0
    assert failed["detail"]["max_attempts"] >= 1
    assert failed["detail"]["segment_id"] == "seg_1"


def test_admin_retry_resets_job_and_appends_audit(settings) -> None:
    client = make_client(settings)
    engine = client.app.state.engine
    jid = make_job(engine, state="failed")
    with engine.begin() as conn:
        conn.execute(update(db.jobs).where(db.jobs.c.id == jid).values(
            attempts=2, error={"code": "boom", "message": "boom"}, progress=5,
            lease_owner="w_dead", lease_expires_at=db.utcnow()))

    r = client.post(f"/api/v1/admin/jobs/{jid}/retry", json={"reason": "incident fixed"})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["state"] == "queued"
    assert job["attempts"] == 0
    assert job["error"] is None
    assert job["progress"] == 0
    assert job["lease_owner"] is None

    with engine.connect() as conn:
        events = db.job_timeline(conn, jid)
        state = db.get_job(conn, jid)["state"]
    assert state == "queued"
    assert any(e["event"] == "admin_retry" and e["detail"]["from"] == "failed"
               for e in events)

    trail = actions(engine)
    assert len(trail) == 1
    assert trail[0]["action"] == "job.retry"
    assert trail[0]["target_id"] == jid
    assert trail[0]["before"] == {"state": "failed"}
    assert trail[0]["after"] == {"state": "queued"}
    assert trail[0]["reason"] == "incident fixed"
    assert trail[0]["actor"] == "operator"


def test_admin_cancel_non_running_job(settings) -> None:
    client = make_client(settings)
    engine = client.app.state.engine
    jid = make_job(engine, state="queued")

    r = client.post(f"/api/v1/admin/jobs/{jid}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "cancelled"

    with engine.connect() as conn:
        events = db.job_timeline(conn, jid)
    assert any(e["event"] == "admin_cancel" and e["detail"]["from"] == "queued"
               for e in events)
    assert actions(engine)[0]["action"] == "job.cancel"


@pytest.mark.parametrize(
    "setup_state,action,message",
    [
        ("queued", "retry", "only failed, cancelled or dead jobs can be retried"),
        ("succeeded", "cancel", "only queued, failed, dead or paused jobs can be cancelled"),
        ("running", "cancel", "only queued, failed, dead or paused jobs can be cancelled"),
    ],
)
def test_admin_job_conflicts(settings, setup_state, action, message) -> None:
    client = make_client(settings)
    engine = client.app.state.engine
    if setup_state == "succeeded":
        jid = make_job(engine)
        with engine.begin() as conn:
            conn.execute(update(db.jobs).where(db.jobs.c.id == jid).values(state="succeeded"))
    else:
        jid = make_job(engine, state=setup_state)

    r = client.post(f"/api/v1/admin/jobs/{jid}/{action}")
    assert r.status_code == 409
    assert r.json()["code"] == "conflict"
    assert r.json()["message"] == message
    assert actions(engine) == []


def test_admin_job_missing_is_404(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/v1/admin/jobs/job_missing").status_code == 404
    assert client.post("/api/v1/admin/jobs/job_missing/retry").status_code == 404


# ---------------------------------------------------------------- catalogue

def test_admin_catalogue_lists_connectors(settings) -> None:
    client = make_client(settings)
    body = client.get("/api/v1/admin/catalogue").json()
    assert {c["adapter_id"] for c in body["connectors"]} == {
        "gutendex", "standardebooks", "openlibrary", "internetarchive"}
    assert all(c["enabled"] is True for c in body["connectors"])
    assert all(c["health_status"] is None for c in body["connectors"])


def test_admin_connector_toggle_audits(settings) -> None:
    client = make_client(settings)
    r = client.put("/api/v1/admin/catalogue/gutendex/enabled",
                   json={"enabled": False, "reason": "test"})
    assert r.status_code == 200
    assert r.json() == {"adapter_id": "gutendex", "enabled": False}
    r = client.put("/api/v1/admin/catalogue/gutendex/enabled",
                   json={"enabled": True, "reason": "test"})
    assert r.json()["enabled"] is True
    trail = actions(client.app.state.engine)
    assert [a["action"] for a in trail] == ["catalogue.connector.set_enabled",
                                            "catalogue.connector.set_enabled"]
    # Newest first: the re-enable, then the disable.
    assert trail[0]["before"] == {"enabled": False}
    assert trail[0]["after"] == {"enabled": True}
    assert trail[1]["before"] == {"enabled": True}
    assert trail[1]["after"] == {"enabled": False}


def test_admin_catalogue_import_requires_known_adapter(settings) -> None:
    client = make_client(settings)
    r = client.post("/api/v1/admin/catalogue/import",
                    json={"adapter_id": "nope", "identifier": "1"})
    assert r.status_code == 404


def test_admin_catalogue_import_enqueues_job(settings) -> None:
    client = make_client(settings)
    r = client.post("/api/v1/admin/catalogue/import",
                    json={"adapter_id": "gutendex", "identifier": "123"})
    assert r.status_code == 200
    assert r.json()["job_id"].startswith("job_")
    assert r.json()["created"] is True
    trail = actions(client.app.state.engine)
    assert trail[0]["action"] == "catalogue.import"


def test_admin_duplicates_empty(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/v1/admin/duplicates").json() == {"duplicates": []}


def run_jobs(client) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    state = client.app.state
    drain(state.engine, "w_test", HANDLERS, state.settings)


def test_admin_retitle_chapter(settings) -> None:
    client = make_client(settings)
    book_id = upload(client, "")
    run_jobs(client)

    chapter_id = client.get(f"/api/v1/books/{book_id}").json()["chapters"][0]["id"]
    r = client.put(f"/api/v1/admin/chapters/{chapter_id}",
                   json={"title": "Custom Title", "confidence": 0.9,
                         "reason": "curator correction"})
    assert r.status_code == 200
    assert r.json() == {"chapter_id": chapter_id, "title": "Custom Title",
                        "confidence": 0.9}

    trail = actions(client.app.state.engine)
    assert trail[0]["action"] == "chapter.retitle"
    assert trail[0]["reason"] == "curator correction"
    assert trail[0]["before"]["title"] != "Custom Title"
    assert trail[0]["after"]["title"] == "Custom Title"


# ---------------------------------------------------------------- works

def test_admin_works_include_private_books_and_audit_updates(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "owner@example.com")
    bid = upload(client, user["access_token"], rights="user_owned")

    # Private works are invisible to anonymous users but present in the admin catalogue.
    assert client.get(f"/api/v1/books/{bid}").status_code == 404
    admin = client.get("/api/v1/admin/works", headers=op_header())
    assert admin.status_code == 200
    body = admin.json()
    assert body["total"] == 1
    work = body["items"][0]
    assert work["id"] == bid
    assert work["shareable"] is False
    assert work["owner_id"].startswith("usr_")
    assert work["chapters"] >= 0

    r = client.patch(f"/api/v1/admin/works/{bid}", headers=op_header(),
                     json={"shareable": True, "status": "ready",
                           "reason": "rights confirmed"})
    assert r.status_code == 200, r.text
    updated = r.json()
    assert updated["shareable"] is True
    assert updated["status"] == "ready"

    # The change takes effect through the normal public visibility path.
    assert client.get(f"/api/v1/books/{bid}").status_code == 200

    trail = actions(client.app.state.engine)
    updates = [a for a in trail if a["action"] == "work.update"]
    assert len(updates) == 1
    assert updates[0]["before"] == {"shareable": False, "status": "new"}
    assert updates[0]["after"] == {"shareable": True, "status": "ready"}
    assert updates[0]["reason"] == "rights confirmed"
    assert updates[0]["actor"] == "operator"
    # The upload and the account creation are audited too.
    assert {a["action"] for a in trail} >= {"user.register", "book.upload", "work.update"}


def test_admin_work_update_missing_is_404(settings) -> None:
    client = make_client(settings)
    r = client.patch("/api/v1/admin/works/bk_missing", json={"shareable": True})
    assert r.status_code == 404
    assert actions(client.app.state.engine) == []


# ---------------------------------------------------------------- feature flags

def test_admin_flag_crud_and_audit(settings) -> None:
    client = make_client(settings)

    assert client.get("/api/v1/admin/flags").json() == []

    created = client.put("/api/v1/admin/flags/tts.enabled",
                         json={"value": {"enabled": False}, "reason": "incident"})
    assert created.status_code == 200, created.text
    assert created.json()["key"] == "tts.enabled"
    assert created.json()["value"] == {"enabled": False}

    updated = client.put("/api/v1/admin/flags/tts.enabled", json={"value": {"enabled": True}})
    assert updated.json()["value"] == {"enabled": True}

    flags = client.get("/api/v1/admin/flags").json()
    assert len(flags) == 1
    assert flags[0] == updated.json()

    assert client.delete("/api/v1/admin/flags/tts.enabled",
                         params={"reason": "done"}).status_code == 204
    assert client.get("/api/v1/admin/flags").json() == []
    assert client.delete("/api/v1/admin/flags/tts.enabled").status_code == 404

    trail = list(reversed(actions(client.app.state.engine)))  # newest first in storage
    assert [a["action"] for a in trail] == ["flag.set", "flag.set", "flag.delete"]
    assert trail[0]["before"] == {"value": None}
    assert trail[0]["after"] == {"value": {"enabled": False}}
    assert trail[1]["before"] == {"value": {"enabled": False}}
    assert trail[1]["reason"] is None
    assert trail[2]["before"] is None


# ---------------------------------------------------------------- providers / overview

def test_admin_providers_are_read_only(settings) -> None:
    client = make_client(settings)
    r = client.get("/api/v1/admin/providers")
    assert r.status_code == 200, r.text
    providers = r.json()
    assert providers
    assert any(p["active"] for p in providers)
    assert all({"id", "model_id", "model_version", "capabilities", "presets"} <= set(p)
               for p in providers)
    assert client.post("/api/v1/admin/providers", json={}).status_code == 405


def test_admin_overview_reports_counts_and_recent_actions(auth_settings) -> None:
    client = make_client(auth_settings)
    engine = client.app.state.engine
    user = register(client, "count@example.com")
    upload(client, user["access_token"], rights="user_owned")
    jid = make_job(engine, state="failed")
    client.post(f"/api/v1/admin/jobs/{jid}/retry", headers=op_header())

    r = client.get("/api/v1/admin/overview", headers=op_header())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["users"] == 1
    assert body["queue"].get("queued", 0) >= 1
    assert body["jobs_by_state"].get("queued", 0) >= 1
    assert body["works_by_status"].get("new", 0) == 1
    assert body["provider"]["active"] is True
    # The retry is the newest audit row; upload + registration are also present.
    assert body["recent_actions"][0]["action"] == "job.retry"
    assert "user.register" in {a["action"] for a in body["recent_actions"]}
    assert "book.upload" in {a["action"] for a in body["recent_actions"]}


# ---------------------------------------------------------------- bookbrain (phase 3)

def test_admin_characters_crud(settings) -> None:
    client = make_client(settings)
    book_id = upload(client, "")
    r = client.post("/api/v1/admin/characters",
                    json={"work_id": book_id, "name": "Marginalia", "role": "character",
                          "reason": "new character"})
    assert r.status_code == 201, r.text
    assert r.json()["characters"][-1]["name"] == "Marginalia"
    cast = client.get(f"/api/v1/books/{book_id}").json()["cast"]
    assert any(char["name"] == "Marginalia" for char in cast)
    r2 = client.post("/api/v1/admin/characters",
                     json={"work_id": book_id, "name": "Marginalia", "reason": "dupe"})
    assert r2.status_code == 409
    trail = actions(client.app.state.engine)
    assert any(a["action"] == "character.create" for a in trail)


def test_admin_dialogue_corrections(settings) -> None:
    client = make_client(settings)
    book_id = upload(client, "")
    run_jobs(client)
    chapter_id = client.get(f"/api/v1/books/{book_id}").json()["chapters"][0]["id"]
    r = client.post(f"/api/v1/admin/chapters/{chapter_id}/corrections",
                    json={"segment_text_hash": "a" * 64, "speaker_name": "Zed",
                          "reason": "test"})
    assert r.status_code == 201, r.text
    corrections = client.get("/api/v1/admin/dialogue-corrections").json()["corrections"]
    assert corrections[0]["speaker_name"] == "Zed"
    trail = actions(client.app.state.engine)
    assert trail[0]["action"] == "dialogue.correction"


# ---------------------------------------------------------------- audit browsing (Phase 6)


def test_audit_browse(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "auditor@example.com", admin=True)
    h = auth_header(user["access_token"])
    upload(client, user["access_token"])

    r = client.get("/api/v1/admin/audit", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 2
    assert "user.register" in {a["action"] for a in body["items"]}
    assert all({"id", "actor", "action", "target_type", "target_id", "created_at"} <= set(a)
               for a in body["items"])

    # Filters.
    by_actor = client.get("/api/v1/admin/audit", headers=h,
                          params={"actor": user["user"]["email"]}).json()
    assert by_actor["total"] >= 1
    assert all(a["actor"] == user["user"]["email"] for a in by_actor["items"])
    assert client.get("/api/v1/admin/audit", headers=h,
                      params={"action": "does.not.exist"}).json()["total"] == 0
    assert client.get("/api/v1/admin/audit", headers=h,
                      params={"target_type": "user",
                              "target_id": user["user"]["id"]}).json()["total"] >= 1

    # Pagination, newest first.
    page = client.get("/api/v1/admin/audit", headers=h, params={"limit": 2}).json()
    assert len(page["items"]) == 2 and page["total"] >= 2
    assert client.get("/api/v1/admin/audit", headers=h,
                      params={"limit": 0}).status_code == 422
    times = [a["created_at"] for a in page["items"]]
    assert times == sorted(times, reverse=True)


# ---------------------------------------------------------------- budgets (Phase 6)


def test_budget_crud_and_audit(settings) -> None:
    client = make_client(settings)
    assert client.get("/api/v1/admin/budgets").json()["items"] == []

    r = client.put("/api/v1/admin/budgets",
                   json={"scope": "book", "entity_id": "bk_test", "limit_ms": 60_000})
    assert r.status_code == 200
    assert r.json()["limit_ms"] == 60_000
    assert r.json()["scope"] == "book"

    # Upsert: setting again replaces the limit.
    r = client.put("/api/v1/admin/budgets",
                   json={"scope": "book", "entity_id": "bk_test", "limit_ms": 30_000})
    assert r.status_code == 200
    assert r.json()["limit_ms"] == 30_000

    listed = client.get("/api/v1/admin/budgets").json()["items"]
    assert [b["entity_id"] for b in listed] == ["bk_test"]

    # Every budget mutation is audited.
    trail = actions(client.app.state.engine)
    assert any(a["action"] == "budget.set" and a["target_id"] == "book:bk_test"
               for a in trail)

    assert client.delete("/api/v1/admin/budgets",
                         params={"scope": "book", "entity_id": "bk_test"}).status_code == 204
    assert client.get("/api/v1/admin/budgets").json()["items"] == []
    assert any(a["action"] == "budget.delete" and a["target_id"] == "book:bk_test"
               for a in actions(client.app.state.engine))


def test_spend_recording(engine) -> None:
    with engine.begin() as conn:
        db.record_spend(conn, scope="book", entity_id="bk_x", quantity_ms=1000)
        db.record_spend(conn, scope="book", entity_id="bk_x",
                        quantity_ms=500, cache_read=True)
        db.set_budget(conn, scope="book", entity_id="bk_x", limit_ms=1000)
    with engine.connect() as conn:
        # Cache reads do not count against the budget.
        assert db.spend_total_ms(conn, scope="book", entity_id="bk_x") == 1000
        assert db.exceeds_budget(conn, scope="book", entity_id="bk_x") is True
    with engine.begin() as conn:
        assert db.delete_budget(conn, scope="book", entity_id="bk_x") is True
    with engine.connect() as conn:
        assert db.get_budget(conn, scope="book", entity_id="bk_x") is None
        assert db.exceeds_budget(conn, scope="book", entity_id="bk_x") is False


def test_book_budget_stops_render(settings, engine) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS

    client = make_client(settings)
    book_id = upload(client, "")
    run_jobs(client)
    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    assert len(chapters) >= 2

    # Render chapter 1: new-generation time is recorded per book.
    chapter_id = chapters[0]["id"]
    r = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, client.app.state.settings)
    with engine.begin() as conn:
        assert db.spend_total_ms(conn, scope="book", entity_id=book_id) > 0
        assert db.exceeds_budget(conn, scope="book", entity_id=book_id) is False
        db.set_budget(conn, scope="book", entity_id=book_id, limit_ms=0)
        assert db.exceeds_budget(conn, scope="book", entity_id=book_id) is True

    # Chapter 2 is unrendered: the tts job fails with budget_exceeded before rendering.
    r = client.post(f"/api/v1/chapters/{chapters[1]['id']}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, client.app.state.settings)
    with engine.connect() as conn:
        job = db.get_job(conn, r.json()["job_id"])
    assert job["state"] == "failed"
    assert job["error"]["code"] == "budget_exceeded"


def test_system_status_reports_host_storage_and_worker(open_settings, monkeypatch) -> None:
    import services.api.services.admin as admin_service

    # Deterministic: a real worker may be listening on the metrics port on this host.
    monkeypatch.setattr(admin_service, "_worker_status",
                        lambda _settings: {"online": False, "state": None,
                                           "model_loaded": None, "rss_bytes": None})
    client = make_client(open_settings)
    r = client.get("/api/v1/admin/system")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["storage"]["media_bytes"] >= 0
    assert body["storage"]["budget_bytes"] is None  # no AAB_MEDIA_BUDGET_GB in tests
    assert [service["name"] for service in body["services"]] == ["aab-api", "aab-worker"]
    # No worker metrics server runs in this test process.
    assert body["worker"]["online"] is False
    assert body["cpu_count"]


def test_system_status_degrades_when_linux_probes_are_missing(open_settings,
                                                              monkeypatch) -> None:
    """The endpoint must render on non-Linux Docker hosts too: nulls, not errors."""
    import services.api.services.admin as admin_service

    monkeypatch.setattr(admin_service, "_meminfo", lambda: None)
    monkeypatch.setattr(admin_service, "_cpu_temperature", lambda: None)
    client = make_client(open_settings)
    r = client.get("/api/v1/admin/system")
    assert r.status_code == 200, r.text
    assert r.json()["memory"] is None
    assert r.json()["temperature_c"] is None


def test_admin_permanent_delete_removes_the_book_and_its_files(auth_settings) -> None:
    client = make_client(auth_settings)
    user = register(client, "owner@example.com")
    admin = register(client, "root@example.com", admin=True)
    bid = upload(client, user["access_token"], rights="user_owned")
    run_jobs(client)
    owner = auth_header(user["access_token"])
    chapter_id = client.get(f"/api/v1/books/{bid}", headers=owner).json()["chapters"][0]["id"]
    client.post(f"/api/v1/chapters/{chapter_id}/audio", headers=owner)
    run_jobs(client)

    engine = client.app.state.engine
    media = client.app.state.settings.media_dir
    book_dir = media / "books" / bid
    assert book_dir.exists()
    with engine.connect() as conn:
        revision_id = conn.execute(sa.select(db.revisions.c.id)
                                   .where(db.revisions.c.work_id == bid)).scalar_one()
        render_set_id = conn.execute(sa.select(db.render_sets.c.id)
                                     .where(db.render_sets.c.chapter_id == chapter_id)
                                     ).scalar_one()
        job_ids = conn.execute(sa.select(db.jobs.c.id).where(db.jobs.c.target_id.in_(
            [bid, chapter_id, revision_id, render_set_id]))).scalars().all()
        assert job_ids
        assert conn.execute(sa.select(sa.func.count()).select_from(db.narration_segments)
                            .where(db.narration_segments.c.chapter_id == chapter_id)).scalar_one() > 0

    # A regular user cannot delete a book permanently.
    assert client.delete(f"/api/v1/admin/works/{bid}",
                         headers=auth_header(user["access_token"])).status_code == 401

    r = client.request("DELETE", f"/api/v1/admin/works/{bid}",
                       headers=auth_header(admin["access_token"]),
                       json={"reason": "rights withdrawn"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert r.json()["files_removed"] >= 1

    assert not book_dir.exists()
    assert client.get(f"/api/v1/books/{bid}").status_code == 404
    with engine.connect() as conn:
        def count(table, condition):
            return conn.execute(sa.select(sa.func.count()).select_from(table)
                                .where(condition)).scalar_one()
        assert count(db.works, db.works.c.id == bid) == 0
        assert count(db.revisions, db.revisions.c.work_id == bid) == 0
        assert count(db.chapters, db.chapters.c.id == chapter_id) == 0
        assert count(db.narration_segments,
                     db.narration_segments.c.chapter_id == chapter_id) == 0
        assert count(db.render_sets, db.render_sets.c.chapter_id == chapter_id) == 0
        assert count(db.voice_profiles, db.voice_profiles.c.work_id == bid) == 0
        assert count(db.characters, db.characters.c.work_id == bid) == 0
        assert count(db.jobs, db.jobs.c.id.in_(job_ids)) == 0
        assert count(db.job_events, db.job_events.c.job_id.in_(job_ids)) == 0

    trail = actions(engine)
    deletes = [a for a in trail if a["action"] == "work.delete"]
    assert len(deletes) == 1
    assert deletes[0]["target_id"] == bid
    assert deletes[0]["before"]["title"]
    assert deletes[0]["reason"] == "rights withdrawn"


def test_admin_permanent_delete_missing_is_404(settings) -> None:
    client = make_client(settings)
    assert client.delete("/api/v1/admin/works/bk_missing").status_code == 404
    assert actions(client.app.state.engine) == []


def test_delete_work_removes_its_catalogue_import_job(engine) -> None:
    with engine.begin() as conn:
        work = db.create_work(conn, title="Edition", author=None, language="en",
                              rights_basis="public_domain", owner_id="usr_owner")
        db.create_revision(conn, work_id=work["id"], source_path="/tmp/edition.txt",
                           language="en", source="internetarchive", external_id="item1")
        own_job, _ = db.enqueue(conn, kind="catalogue.import", target_type="catalogue",
                               target_id="internetarchive:item1",
                               idempotency_key="cat:own", requested_by="usr_owner")
        other_job, _ = db.enqueue(conn, kind="catalogue.import", target_type="catalogue",
                                  target_id="internetarchive:item1",
                                  idempotency_key="cat:other", requested_by="usr_other")
    with engine.begin() as conn:
        db.delete_work(conn, work["id"])
    with engine.connect() as conn:
        remaining = set(conn.execute(sa.select(db.jobs.c.id)).scalars().all())
    assert own_job not in remaining
    assert other_job in remaining


def test_pause_and_resume_only_a_chapter_tts_job(engine) -> None:
    from aab_core import Conflict
    from aab_jobs import JobPaused, check_paused

    with engine.begin() as conn:
        tts_id, _ = db.enqueue(conn, kind="tts.chapter", target_type="render_set",
                              target_id="rs_pause", idempotency_key="pause:tts")
        ingest_id, _ = db.enqueue(conn, kind="ingest.revision", target_type="revision",
                                  target_id="rev_pause", idempotency_key="pause:ingest")
    with engine.begin() as conn:
        assert db.admin_pause_job(conn, tts_id)["state"] == "paused"
    with engine.begin() as conn:
        # A worker shutdown while the job is paused must not requeue it.
        db.requeue_job(conn, tts_id, reason="worker shutdown")
    with engine.connect() as conn:
        assert db.get_job(conn, tts_id)["state"] == "paused"
    with pytest.raises(JobPaused):
        check_paused(engine, tts_id)
    with engine.begin() as conn:
        claimed = db.claim_job(conn, "worker")
    assert claimed is not None and claimed["id"] == ingest_id

    with engine.begin() as conn:
        resumed = db.admin_resume_job(conn, tts_id)
    assert resumed["state"] == "queued"
    check_paused(engine, tts_id)

    with engine.begin() as conn:
        with pytest.raises(Conflict):
            db.admin_pause_job(conn, ingest_id)
