"""Catalogue sources (Open Library, Internet Archive), discovery rails and trending."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import aab_catalogue
from aab_catalogue import SearchResult
from aab_catalogue.internetarchive import InternetArchive, archive_edition, catalogue_language
from aab_catalogue.openlibrary import OpenLibrary
from services.api.app import create_app

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET)


def test_catalogue_language_normalisation() -> None:
    assert catalogue_language("eng") == "en"
    assert catalogue_language(["fre"]) == "fr"
    assert catalogue_language("English") == "en"
    assert catalogue_language("ja") == "ja"
    assert catalogue_language(None) == "en"


def test_archive_edition_prefers_the_djvu_text(monkeypatch) -> None:
    metadata = {
        "title": "Old Book", "creator": ["Someone"], "language": ["eng"],
        "description": {"value": "A tale"},
        "files": [
            {"name": "oldbook.pdf", "format": "Text PDF"},
            {"name": "oldbook_djvu.txt", "format": "DjVuTXT"},
            {"name": "oldbook_meta.txt", "format": "Metadata"},
        ],
    }
    record = archive_edition("oldbook", metadata)
    assert record is not None
    assert record.title == "Old Book"
    assert record.author == "Someone"
    assert record.language == "en"
    assert record.description == "A tale"
    assert record.source_url.endswith("/oldbook_djvu.txt")
    assert record.source_extension == ".txt"
    assert record.cover_url.endswith("/oldbook")


def test_archive_edition_skips_restricted_items() -> None:
    assert archive_edition("locked", {"access-restricted-item": "true",
                                      "files": [{"name": "a_djvu.txt"}]}) is None
    assert archive_edition("empty", {"title": "No files", "files": []}) is None


def test_internet_archive_search(monkeypatch) -> None:
    seen = {}

    def fake_fetch_json(url, timeout=20.0):
        seen["url"] = url
        return {"response": {"docs": [
            {"identifier": "item1", "title": "T1", "creator": "A", "language": "eng"},
            {"title": "no identifier"},
        ]}}

    monkeypatch.setattr("aab_catalogue.internetarchive.fetch_json", fake_fetch_json)
    results = InternetArchive().search("moby dick")
    assert [r.identifier for r in results] == ["item1"]
    assert results[0].language == "en"
    assert "moby+dick" in seen["url"]
    # Only items with OCR text are listed: they are the ones that can be imported.
    assert "DjVuTXT" in seen["url"]


def test_open_library_search_and_import(monkeypatch) -> None:
    calls = []

    def fake_fetch_json(url, timeout=20.0):
        calls.append(url)
        if "/search.json" in url:
            return {"docs": [{"key": "/works/OL1W", "title": "A Work",
                              "author_name": ["An Author"], "language": ["fre"],
                              "public_scan_b": True,
                              "ebook_access": "public", "ia": ["edition1"]}]}
        if "/editions.json" in url:
            return {"entries": [{"ocaid": "edition1"}]}
        if "archive.org/metadata/edition1" in url:
            return {"title": "Edition", "files": [{"name": "edition1_djvu.txt",
                                                    "format": "DjVuTXT"}]}
        raise AssertionError(url)

    monkeypatch.setattr("aab_catalogue.openlibrary.fetch_json", fake_fetch_json)
    monkeypatch.setattr("aab_catalogue.internetarchive.fetch_json", fake_fetch_json)
    adapter = OpenLibrary()
    results = adapter.search("a work")
    assert results[0].identifier == "OL1W"
    assert results[0].language == "fr"
    record = adapter.fetch_item("OL1W")
    assert record is not None
    assert record.title == "Edition"
    assert any("editions.json" in url for url in calls)


def test_discover_skips_a_failing_source(monkeypatch) -> None:
    class Broken:
        id = "broken"
        name = "Broken"

        def discover_hot(self, limit=12, timeout=8.0):
            raise TimeoutError("no answer")

    class Working:
        id = "working"
        name = "Working"

        def discover_hot(self, limit=12, timeout=8.0):
            return [SearchResult(source="working", identifier="1", title="Found",
                                  author=None, language="en",
                                  rights_basis="public_domain_us")]

    monkeypatch.setattr(aab_catalogue, "ADAPTERS",
                        {"broken": Broken(), "working": Working()})
    results = aab_catalogue.discover("hot")
    assert [r.title for r in results] == ["Found"]


def test_archive_edition_skips_lending_library_items() -> None:
    # The reported failure: search lists it, but the text file answers HTTP 401.
    lending = {"title": "Borrowable", "collection": ["inlibrary", "americana"],
               "files": [{"name": "x_djvu.txt", "format": "DjVuTXT"}]}
    assert archive_edition("bwb_P8-AXM-335", lending) is None
    flagged = {"access-restricted-item": True,
               "files": [{"name": "x_djvu.txt"}]}
    assert archive_edition("flagged", flagged) is None
    private_file = {"title": "Mixed",
                    "files": [{"name": "x_djvu.txt", "format": "DjVuTXT",
                               "private": "true"},
                              {"name": "x.txt", "format": "Single Page Processed"}]}
    record = archive_edition("mixed", private_file)
    assert record is not None and record.source_url.endswith("/x.txt")


def test_search_results_carry_cover_and_teaser(monkeypatch) -> None:
    payload = {"results": [{
        "id": 7, "title": "Covered", "authors": [{"name": "A. Author"}],
        "languages": ["en"],
        "formats": {"image/jpeg": "https://example.test/cover.jpg",
                    "text/plain": "https://example.test/7.txt"},
        "summaries": ["A short teaser."],
    }]}
    monkeypatch.setattr("aab_catalogue.gutendex.fetch_json",
                        lambda url, timeout=20.0: payload)
    result = aab_catalogue.get_adapter("gutendex").search("covered")[0]
    assert result.cover_url == "https://example.test/cover.jpg"
    assert result.description == "A short teaser."


def test_open_library_cover_and_first_sentence(monkeypatch) -> None:
    monkeypatch.setattr(
        "aab_catalogue.openlibrary.fetch_json",
        lambda url, timeout=20.0: {"docs": [{
            "key": "/works/OL9W", "title": "T", "author_name": ["A"],
            "language": ["eng"], "cover_i": 42, "public_scan_b": True,
            "ebook_access": "public", "ia": ["scan1"],
            "first_sentence": ["It began."],
        }]})
    result = aab_catalogue.get_adapter("openlibrary").search("t")[0]
    assert result.cover_url == "https://covers.openlibrary.org/b/id/42-M.jpg"
    assert result.description == "It began."


def test_open_library_import_fills_missing_archive_metadata(monkeypatch) -> None:
    """A scanned item often has no title/author; the Open Library record supplies them."""
    def fake_fetch_json(url, timeout=20.0):
        if "/editions.json" in url:
            return {"entries": [{"ocaid": "scanned-item", "title": "Edition Title"}]}
        if "/works/OL5W.json" in url:
            return {"title": "Work Title",
                    "authors": [{"author": {"key": "/authors/OL1A"}}],
                    "description": {"value": "Work description"}}
        if "/authors/OL1A.json" in url:
            return {"name": "Work Author"}
        if "archive.org/metadata/scanned-item" in url:
            return {"files": [{"name": "scanned-item_djvu.txt",
                               "format": "DjVuTXT"}]}
        raise AssertionError(url)

    monkeypatch.setattr("aab_catalogue.openlibrary.fetch_json", fake_fetch_json)
    monkeypatch.setattr("aab_catalogue.internetarchive.fetch_json", fake_fetch_json)
    record = OpenLibrary().fetch_item("OL5W")
    assert record is not None
    assert record.title == "Edition Title"
    assert record.author == "Work Author"
    assert record.description == "Work description"


def test_open_library_hides_lending_only_works(monkeypatch) -> None:
    monkeypatch.setattr(
        "aab_catalogue.openlibrary.fetch_json",
        lambda url, timeout=20.0: {"docs": [
            {"key": "/works/OL1W", "title": "Public", "public_scan_b": True,
             "ebook_access": "public", "ia": ["scan1"]},
            {"key": "/works/OL2W", "title": "Borrowable", "public_scan_b": False},
        ]})
    results = aab_catalogue.get_adapter("openlibrary").search("x")
    assert [result.title for result in results] == ["Public"]


def test_open_library_import_full_flow(auth_settings, monkeypatch) -> None:
    """Search → account import → ingest → book detail → generate all → chapter audio.

    Everything after the provider download is the real pipeline: the catalogue worker,
    the ingest worker (chapter splitting, cast, narration segments) and the TTS worker
    with the fake speech provider.
    """
    from services.worker.worker.main import HANDLERS  # noqa: F401 - registers handlers
    from test_api import run_jobs

    text = "\n\n".join(
        f"CHAPTER {index}\n\n" + ("The quick brown fox jumps over the lazy dog. " * 40)
        for index in range(1, 4)
    ).encode()
    calls = {"downloads": 0}

    def fake_fetch_json(url, timeout=20.0):
        if "/search.json" in url:
            return {"docs": [{"key": "/works/OL1W", "title": "Remote Classic",
                              "author_name": ["Remote Author"],
                              "language": ["eng"], "public_scan_b": True,
                              "ebook_access": "public", "ia": ["remote-item"]}]}
        if "/editions.json" in url:
            return {"entries": [{"ocaid": "remote-item", "public_scan_b": True}]}
        if "archive.org/metadata/remote-item" in url:
            return {"title": "Remote Classic", "creator": "Remote Author",
                    "language": ["eng"],
                    "files": [{"name": "remote-item_djvu.txt", "format": "DjVuTXT"}]}
        raise AssertionError(url)

    def fake_fetch_bytes(url, timeout=60.0):
        if url.endswith("/remote-item_djvu.txt"):
            calls["downloads"] += 1
            return text
        # The archive cover URL has no file suffix; the worker must sniff the bytes.
        return b"\x89PNG\r\n\x1a\ncover-bytes"

    monkeypatch.setattr("aab_catalogue.openlibrary.fetch_json", fake_fetch_json)
    monkeypatch.setattr("aab_catalogue.internetarchive.fetch_json", fake_fetch_json)
    monkeypatch.setattr("services.worker.worker.jobs.catalogue.aab_catalogue.fetch_bytes",
                        fake_fetch_bytes)
    # Keep the search step to the source under test; other adapters would hit the network.
    monkeypatch.setattr(aab_catalogue, "ADAPTERS",
                        {"openlibrary": aab_catalogue.get_adapter("openlibrary")})

    client = TestClient(create_app(auth_settings))
    # The first account is the administrator, so create it before the reader under test.
    client.post("/api/v1/auth/register",
                json={"email": "admin@example.com", "password": "password1234"})
    registered = client.post("/api/v1/auth/register",
                             json={"email": "reader@example.com",
                                   "password": "password1234"}).json()
    assert registered["user"]["role"] == "user"
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    # A provider of the account's own lifts the shared-model quota.
    assert client.put("/api/v1/me/llm/config", headers=headers, json={
        "kind": "openai_compatible", "base_url": "https://93.184.216.34/v1",
        "model": "account-model", "api_key": "sk-account-9876",
        "timeout_s": 30, "max_tokens": 800,
    }).status_code == 200

    # 1. The search result is importable.
    results = client.get("/api/v1/catalogue/search?q=remote").json()["results"]
    assert results and results[0]["source_name"] == "Open Library"
    assert results[0]["cover_url"] is None or results[0]["cover_url"].startswith("/")

    # 2. Import queues a job that downloads the edition.
    imported = client.post("/api/v1/catalogue/import", headers=headers,
                           json={"adapter_id": "openlibrary", "identifier": "OL1W"})
    assert imported.status_code == 202, imported.text
    run_jobs(client)  # catalogue.import
    run_jobs(client)  # ingest.revision
    assert calls["downloads"] == 1

    # 3. Ingest produced a complete book owned by the importer.
    page = client.get("/api/v1/books", headers=headers).json()
    book = next(item for item in page["items"] if item["title"] == "Remote Classic")
    assert book["mine"] is True
    detail = client.get(f"/api/v1/books/{book['id']}", headers=headers).json()
    assert detail["work"]["author"] == "Remote Author"
    # The suffixless archive cover was sniffed and cached as a local media file.
    assert detail["work"]["cover_url"].startswith("/media/books/")
    assert detail["revision_status"] == "ready"
    assert len(detail["chapters"]) == 3
    assert all(chapter["status"] == "not_started" for chapter in detail["chapters"])
    assert detail["cast"]
    assert detail["owned_by_me"] is True
    my_books = client.get("/api/v1/me/books", headers=headers).json()["items"]
    assert [item["id"] for item in my_books] == [book["id"]]
    assert my_books[0]["voices"]

    # 4. Whole-book generation queues every chapter, then the TTS worker renders them.
    generated = client.post(f"/api/v1/books/{book['id']}/generate", headers=headers)
    assert generated.status_code == 202, generated.text
    assert generated.json()["jobs_created"] == 3
    assert generated.json()["deferred"] == 0
    run_jobs(client)

    # 5. Every chapter has playable audio, and the master is served by the API.
    for chapter in detail["chapters"]:
        manifest = client.get(f"/api/v1/chapters/{chapter['id']}/audio", headers=headers)
        assert manifest.status_code == 200, manifest.text
        body = manifest.json()
        assert body["segments"]
        assert body["master_url"]
        assert body["complete"] is True
    first = client.get(f"/api/v1/chapters/{detail['chapters'][0]['id']}/audio",
                       headers=headers).json()
    audio = client.get(first["master_url"], headers=headers)
    assert audio.status_code == 200
    assert audio.content


def test_highlights_endpoint_degrades_per_rail(settings, monkeypatch) -> None:
    monkeypatch.setattr(
        aab_catalogue, "ADAPTERS",
        {"discover": type("A", (), {
            "id": "discover", "name": "Discover",
            "discover_hot": lambda self, limit=12, timeout=8.0: [
                SearchResult(source="discover", identifier="1", title="Hot Book",
                             author=None, language="en",
                             rights_basis="public_domain_us")],
            "discover_trending": lambda self, limit=12, timeout=8.0: (_ for _ in ()).throw(
                TimeoutError("down")),
        })()})
    client = TestClient(create_app(settings))
    body = client.get("/api/v1/catalogue/highlights").json()
    assert [item["title"] for item in body["hot"]] == ["Hot Book"]
    assert body["hot"][0]["source_name"] == "Discover"
    assert body["trending"] == []
    assert body["latest"] == []
