"""Public catalogue sources: unified search, user import ownership and quota."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_catalogue
import aab_db as db
from aab_catalogue import EditionRecord, SearchResult
from aab_jobs import drain
from services.api.app import create_app
from services.worker.worker.main import HANDLERS

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
OP_TOKEN = "opsecret"


class FakeAdapter:
    id = "fake"
    name = "Fake Library"

    def search(self, query: str) -> list[SearchResult]:
        return [SearchResult(source=self.id, identifier="42", title="Remote Result",
                             author="Remote Author", language="en",
                             rights_basis="public_domain_us")]

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        if identifier not in {"42", "43"}:
            return None
        return EditionRecord(
            identifier=identifier,
            title="Remote Book" if identifier == "42" else "Second Remote Book",
            author="Remote Author", language="en", rights_basis="public_domain_us",
            source_url=f"https://example.test/remote-{identifier}.txt",
            source_extension=".txt")


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET, admin_token=OP_TOKEN)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def register(client: TestClient, email: str) -> dict:
    response = client.post("/api/v1/auth/register",
                           json={"email": email, "password": "password1234"})
    assert response.status_code == 201, response.text
    return response.json()


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def run_jobs(client: TestClient) -> None:
    state = client.app.state
    drain(state.engine, "w_test", HANDLERS, state.settings)


def test_search_reports_the_friendly_source_name(auth_settings, monkeypatch) -> None:
    monkeypatch.setattr(aab_catalogue, "ADAPTERS", {"fake": FakeAdapter()})
    client = make_client(auth_settings)
    results = client.get("/api/v1/catalogue/search?q=remote").json()["results"]
    assert results[0]["source"] == "fake"
    assert results[0]["source_name"] == "Fake Library"
    assert results[0]["title"] == "Remote Result"


def test_search_skips_a_source_that_times_out(auth_settings, monkeypatch) -> None:
    class SlowAdapter(FakeAdapter):
        id = "slow"
        name = "Slow Library"

        def search(self, query: str) -> list[SearchResult]:
            raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(aab_catalogue, "ADAPTERS",
                        {"fake": FakeAdapter(), "slow": SlowAdapter()})
    client = make_client(auth_settings)
    response = client.get("/api/v1/catalogue/search?q=remote")
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [result["source"] for result in results] == ["fake"]


def test_fetch_bytes_wraps_a_stalled_read(monkeypatch) -> None:
    def timing_out(*_args, **_kwargs):
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(aab_catalogue.urllib.request, "urlopen", timing_out)
    with pytest.raises(aab_catalogue.CatalogueError):
        aab_catalogue.fetch_bytes("https://example.test/book.txt")


def test_user_import_is_owned_by_the_account_and_counts_against_quota(
        auth_settings, monkeypatch) -> None:
    monkeypatch.setattr(aab_catalogue, "ADAPTERS", {"fake": FakeAdapter()})
    monkeypatch.setattr(aab_catalogue, "fetch_bytes",
                        lambda url, timeout=20.0: SAMPLE.read_bytes())
    client = make_client(auth_settings)
    register(client, "admin@example.com")
    user = register(client, "reader@example.com")
    headers = auth_header(user["access_token"])

    imported = client.post("/api/v1/catalogue/import", headers=headers,
                           json={"adapter_id": "fake", "identifier": "42"})
    assert imported.status_code == 202, imported.text
    job_id = imported.json()["job_id"]
    with client.app.state.engine.connect() as conn:
        job = conn.execute(sa.select(db.jobs).where(db.jobs.c.id == job_id)).mappings().one()
    assert job["requested_by"] == user["user"]["id"]
    # The request's client address is kept with the job for the audit trail.
    assert job["request_ip"] == "testclient"

    run_jobs(client)

    with client.app.state.engine.connect() as conn:
        work = conn.execute(sa.select(db.works).where(
            db.works.c.title == "Remote Book")).mappings().one()
        ingest = conn.execute(sa.select(db.jobs).where(
            db.jobs.c.kind == "ingest.revision",
            db.jobs.c.target_id.in_(sa.select(db.revisions.c.id).where(
                db.revisions.c.work_id == work["id"])))).mappings().one()
    assert work["owner_id"] == user["user"]["id"]
    assert ingest["requested_by"] == user["user"]["id"]
    # Importing puts the book on the importer's shelf right away.
    shelf = client.get("/api/v1/library", headers=headers).json()["items"]
    assert [item["id"] for item in shelf] == [work["id"]]

    # Re-importing an item this account already owns is a restore, not a new book:
    # it must not create a duplicate or consume another shared-model slot.
    second = client.post("/api/v1/catalogue/import", headers=headers,
                         json={"adapter_id": "fake", "identifier": "42"})
    assert second.status_code == 202, second.text
    assert second.json()["restored"] is True
    assert second.json()["work_id"] == work["id"]
    with client.app.state.engine.connect() as conn:
        assert int(conn.execute(
            sa.select(sa.func.count()).select_from(db.works)).scalar_one()) == 1

    # A genuinely new book still runs into the weekly allowance.
    third = client.post("/api/v1/catalogue/import", headers=headers,
                        json={"adapter_id": "fake", "identifier": "43"})
    assert third.status_code == 429, third.text


def test_import_uses_the_catalogue_card_when_the_edition_is_bare(
        auth_settings, monkeypatch) -> None:
    """A scanned edition with only an identifier still gets the card's title/author."""
    class BareAdapter:
        id = "bare"
        name = "Bare Library"

        def fetch_item(self, identifier: str) -> EditionRecord:
            return EditionRecord(
                identifier=identifier, title=identifier, author=None,
                language="en", rights_basis="public_domain_us",
                source_url="https://example.test/bare.txt", source_extension=".txt")

    monkeypatch.setattr(aab_catalogue, "ADAPTERS", {"bare": BareAdapter()})
    monkeypatch.setattr(aab_catalogue, "fetch_bytes",
                        lambda url, timeout=60.0: SAMPLE.read_bytes())
    client = make_client(auth_settings)
    user = register(client, "reader@example.com")
    headers = auth_header(user["access_token"])

    imported = client.post("/api/v1/catalogue/import", headers=headers, json={
        "adapter_id": "bare", "identifier": "bwb_KS-179-237",
        "title": "Metamorphosis", "author": "Franz Kafka", "language": "de"})
    assert imported.status_code == 202, imported.text
    run_jobs(client)

    with client.app.state.engine.connect() as conn:
        work = conn.execute(sa.select(db.works).where(
            db.works.c.title == "Metamorphosis")).mappings().one()
        assert work["author"] == "Franz Kafka"
        assert [row["work_id"] for row in conn.execute(
            sa.select(db.library_entries)).mappings()] == [work["id"]]


def test_reimport_restores_the_deleted_copy_with_progress_and_bookmarks(
        auth_settings, monkeypatch) -> None:
    """Deleting only hides a book; re-importing the item must bring that copy back."""
    monkeypatch.setattr(aab_catalogue, "ADAPTERS", {"fake": FakeAdapter()})
    monkeypatch.setattr(aab_catalogue, "fetch_bytes",
                        lambda url, timeout=20.0: SAMPLE.read_bytes())
    client = make_client(auth_settings)
    user = register(client, "reader@example.com")
    headers = auth_header(user["access_token"])

    imported = client.post("/api/v1/catalogue/import", headers=headers,
                           json={"adapter_id": "fake", "identifier": "42"})
    assert imported.status_code == 202, imported.text
    run_jobs(client)

    with client.app.state.engine.connect() as conn:
        work = conn.execute(sa.select(db.works).where(
            db.works.c.title == "Remote Book")).mappings().one()
        chapter = conn.execute(sa.select(db.chapters).where(
            db.chapters.c.revision_id.in_(sa.select(db.revisions.c.id).where(
                db.revisions.c.work_id == work["id"])))).mappings().first()
    chapter_id = chapter["id"]

    # Imports made before edition provenance existed only have the audit trail.
    with client.app.state.engine.begin() as conn:
        conn.execute(sa.update(db.editions)
                     .where(db.editions.c.work_id == work["id"])
                     .values(source="upload", external_id=None))

    assert client.put(f"/api/v1/library/progress/{chapter_id}", headers=headers,
                      json={"position_ms": 4242, "duration_ms": 9000}).status_code == 200
    assert client.post(f"/api/v1/library/bookmarks/{chapter_id}", headers=headers,
                       json={"position_ms": 4242, "label": "resume"}).status_code == 200

    deleted = client.post(f"/api/v1/library/works/{work['id']}/hide", headers=headers)
    assert deleted.status_code == 204, deleted.text
    assert [item["id"] for item in
            client.get("/api/v1/library/hidden", headers=headers).json()["items"]] == [work["id"]]
    assert client.get("/api/v1/library", headers=headers).json()["items"] == []

    again = client.post("/api/v1/catalogue/import", headers=headers,
                        json={"adapter_id": "fake", "identifier": "42"})
    assert again.status_code == 202, again.text
    body = again.json()
    assert body["restored"] is True
    assert body["created"] is False
    assert body["work_id"] == work["id"]

    shelf = client.get("/api/v1/library", headers=headers).json()["items"]
    assert [item["id"] for item in shelf] == [work["id"]]
    assert client.get("/api/v1/library/hidden", headers=headers).json()["items"] == []
    progress = client.get(f"/api/v1/library/progress/{chapter_id}",
                          headers=headers).json()
    assert progress["position_ms"] == 4242
    assert [item["label"] for item in
            client.get("/api/v1/library/bookmarks", headers=headers).json()["items"]] == ["resume"]
    with client.app.state.engine.connect() as conn:
        assert int(conn.execute(
            sa.select(sa.func.count()).select_from(db.works)).scalar_one()) == 1
