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
        if identifier != "42":
            return None
        return EditionRecord(
            identifier=identifier, title="Remote Book", author="Remote Author",
            language="en", rights_basis="public_domain_us",
            source_url="https://example.test/remote.txt", source_extension=".txt")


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

    # The imported book consumed the shared-model book slot.
    second = client.post("/api/v1/catalogue/import", headers=headers,
                         json={"adapter_id": "fake", "identifier": "42"})
    assert second.status_code == 429, second.text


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
