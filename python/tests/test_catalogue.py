"""Catalogue connectors, MinHash duplicates, and catalogue admin/search coverage."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import sqlalchemy as sa

import aab_catalogue
import aab_db as db
from aab_catalogue import ADAPTERS, EditionRecord, SearchResult
from aab_core.minhash import minhash_signature, signature_similarity

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


# ---------------------------------------------------------------- MinHash

def test_minhash_signature_similarity() -> None:
    text = ("The quick brown fox jumps over the lazy dog and runs away "
            "through the forest at sunset")
    same = "The quick brown fox jumps over the lazy dog and runs away " \
           "through the forest at sunset"
    different = ("A completely different story about someone going to market "
                 "and buying vegetables for dinner tonight")
    assert signature_similarity(minhash_signature(text), minhash_signature(same)) == 1.0
    assert signature_similarity(minhash_signature(text),
                                minhash_signature(different)) < 0.3
    assert signature_similarity([], []) == 0.0


# ---------------------------------------------------------------- Gutendex adapter

def _gutendex_payload() -> dict:
    return {"results": [{
        "id": 123, "title": "A Tale", "authors": [{"name": "A. Author"}],
        "languages": ["en"],
        "formats": {"text/plain; charset=utf-8": "https://gutendex.example/tp/123.txt",
                    "application/epub+zip": "https://gutendex.example/123.epub"},
    }]}


def test_gutendex_search_mapping(monkeypatch) -> None:
    urls: list[str] = []

    def fake_json(url, timeout=30.0):
        urls.append(url)
        return _gutendex_payload()

    monkeypatch.setattr(aab_catalogue.gutendex, "fetch_json", fake_json)
    results = ADAPTERS["gutendex"].search("tale")
    assert results == [SearchResult(source="gutendex", identifier="123", title="A Tale",
                                    author="A. Author", language="en",
                                    rights_basis="public_domain_us",
                                    territories=("US",))]
    # The canonical path avoids a 301 on every search.
    assert urls == ["https://gutendex.com/books/?search=tale&per_page=50"]


def test_gutendex_fetch_item(monkeypatch) -> None:
    urls: list[str] = []

    def fake_json(url, timeout=30.0):
        urls.append(url)
        return _gutendex_payload()

    monkeypatch.setattr(aab_catalogue.gutendex, "fetch_json", fake_json)
    record = ADAPTERS["gutendex"].fetch_item("123")
    assert record is not None
    assert record.title == "A Tale"
    assert record.author == "A. Author"
    assert record.rights_basis == "public_domain_us"
    assert record.source_url == "https://gutendex.example/tp/123.txt"
    assert record.source_extension == ".txt"
    # Gutendex filters by ``ids``; ``?id=`` answers 503 or hangs.
    assert urls == ["https://gutendex.com/books/?ids=123"]


def test_gutendex_fetch_item_prefers_the_requested_id(monkeypatch) -> None:
    payload = {"results": [
        {"id": 999, "title": "Other", "formats": {"text/plain": "https://x/999.txt"}},
        {"id": 123, "title": "Wanted", "formats": {"text/plain": "https://x/123.txt"}},
    ]}
    monkeypatch.setattr(aab_catalogue.gutendex, "fetch_json",
                        lambda url, timeout=30.0: payload)
    record = ADAPTERS["gutendex"].fetch_item("123")
    assert record is not None
    assert record.title == "Wanted"
    assert record.source_url == "https://x/123.txt"


def test_catalogue_http_error_retryability(monkeypatch) -> None:
    import urllib.error

    def failing(code: int):
        def _open(*_args, **_kwargs):
            raise urllib.error.HTTPError("https://example.test/x", code, "boom", None, None)
        return _open

    for code, expected in ((429, True), (408, True), (503, True), (404, False)):
        monkeypatch.setattr(aab_catalogue.urllib.request, "urlopen", failing(code))
        with pytest.raises(aab_catalogue.CatalogueError) as info:
            aab_catalogue.fetch_bytes("https://example.test/x")
        assert info.value.retryable is expected, code


# ---------------------------------------------------------------- Open Library adapter

def test_openlibrary_falls_back_to_archive_items(monkeypatch) -> None:
    """Editions with no usable scan must not hide a public archive copy."""
    def fake_json(url, timeout=20.0):
        if "advancedsearch" in url:
            return {"response": {"docs": [{"identifier": "restricted"},
                                          {"identifier": "public"}]}}
        if "editions.json" in url:
            return {"entries": []}
        if "/works/OL999W.json" in url:
            return {"title": "A Work"}
        raise AssertionError(url)

    def fake_archive(identifier):
        if identifier != "public":
            return None
        return EditionRecord(identifier=identifier, title=identifier, author=None,
                             language="en", rights_basis="public_domain_us",
                             source_url="https://archive.example/public.txt")

    monkeypatch.setattr(aab_catalogue.openlibrary, "fetch_json", fake_json)
    monkeypatch.setattr(aab_catalogue.openlibrary, "archive_edition", fake_archive)
    record = ADAPTERS["openlibrary"].fetch_item("OL999W")
    assert record is not None
    assert record.identifier == "public"
    assert record.title == "A Work"


# ---------------------------------------------------------------- Standard Ebooks adapter

def _stddev_feed() -> str:
    entry = ET.Element(f"{{{aab_catalogue.stddev.ATOM}}}entry")
    title = ET.SubElement(entry, f"{{{aab_catalogue.stddev.ATOM}}}title")
    title.text = "Sense and Sensibility"
    author = ET.SubElement(entry, f"{{{aab_catalogue.stddev.ATOM}}}author")
    name = ET.SubElement(author, f"{{{aab_catalogue.stddev.ATOM}}}name")
    name.text = "Jane Austen"
    identifier = ET.SubElement(entry, f"{{{aab_catalogue.stddev.DC}}}identifier")
    identifier.text = ("https://standardebooks.org/ebooks/"
                       "jane-austen/sense-and-sensibility")
    language = ET.SubElement(entry, f"{{{aab_catalogue.stddev.DC}}}language")
    language.text = "en"
    root = ET.Element(f"{{{aab_catalogue.stddev.ATOM}}}feed")
    root.append(entry)
    return ET.tostring(root).decode()


def test_stddev_search_and_fetch_item(monkeypatch) -> None:
    monkeypatch.setattr(aab_catalogue.stddev, "fetch_xml", lambda url: _stddev_feed())
    results = ADAPTERS["standardebooks"].search("sense")
    assert len(results) == 1
    assert results[0].title == "Sense and Sensibility"
    assert results[0].author == "Jane Austen"
    assert results[0].identifier == ("https://standardebooks.org/ebooks/"
                                     "jane-austen/sense-and-sensibility")

    record = ADAPTERS["standardebooks"].fetch_item(
        "https://standardebooks.org/ebooks/jane-austen/sense-and-sensibility")
    assert record is not None
    assert record.source_url == ("https://standardebooks.org/ebooks/"
                                 "jane-austen/sense-and-sensibility"
                                 "/downloads/sense-and-sensibility.epub")
    assert record.source_extension == ".epub"


# ---------------------------------------------------------------- duplicates

def test_record_duplicate_candidates(engine, settings, sample_path) -> None:
    sig = minhash_signature(SAMPLE.read_bytes().decode())
    with engine.begin() as conn:
        work = db.create_work(conn, title="W", author=None, language="en",
                              rights_basis="user_owned")
        rev1 = db.create_revision(conn, work_id=work["id"], source_path="/x.txt",
                                  language="en")
        rev2 = db.create_revision(conn, work_id=work["id"], source_path="/y.txt",
                                  language="en")
        db.set_revision_minhash(conn, rev1["id"], sig)
        db.set_revision_minhash(conn, rev2["id"], sig)
        dups = db.record_duplicate_candidates(conn, rev2["id"])
    assert len(dups) == 1
    assert dups[0]["revision_id"] == rev2["id"]
    assert dups[0]["candidate_id"] == rev1["id"]
    assert dups[0]["similarity"] == 1.0
    with engine.connect() as conn:
        assert len(db.list_duplicate_candidates(conn)) == 1

    with engine.begin() as conn:
        work2 = db.create_work(conn, title="W2", author=None, language="en",
                               rights_basis="user_owned")
        rev3 = db.create_revision(conn, work_id=work2["id"], source_path="/z.txt",
                                  language="en")
        db.set_revision_minhash(conn, rev3["id"],
                                minhash_signature("A totally different book about "
                                                  "something else entirely here"))
        assert db.record_duplicate_candidates(conn, rev3["id"]) == []


# ---------------------------------------------------------------- worker handler

def test_catalogue_card_language_beats_a_wrong_edition_default() -> None:
    from services.worker.worker.jobs import catalogue as catalogue_job

    record = EditionRecord(
        identifier="scanned", title="Srimad Bhagavat", author=None,
        # Scanned archive.org items often omit a language; the adapter's fallback "en"
        # must not overwrite the Hindi card the user actually clicked.
        language="en", rights_basis="public_domain_us",
        source_url="https://archive.org/download/scanned/book_djvu.txt",
    )
    title, author, language = catalogue_job._metadata(record, {"language": "hi"})
    assert (title, author, language) == ("Srimad Bhagavat", None, "hi")
    # Without a card language the edition metadata is the fallback.
    assert catalogue_job._metadata(record, {})[2] == "en"


def test_catalogue_import_worker_handler(engine, settings, monkeypatch,
                                          sample_path) -> None:
    from services.worker.worker.jobs import catalogue as catalogue_job

    record = EditionRecord(
        identifier="12345", title="A Catalogue Book", author="Some Author",
        language="en", rights_basis="public_domain_us", territories=("US",),
        source_url="https://gutendex.example/tp/12345.txt", source_extension=".txt",
    )

    class FakeAdapter:
        id = "gutendex"
        name = "Project Gutenberg (Gutendex)"

        def fetch_item(self, identifier: str):
            return record

    monkeypatch.setitem(aab_catalogue.ADAPTERS, "gutendex", FakeAdapter())
    monkeypatch.setattr(aab_catalogue, "fetch_bytes",
                        lambda url, timeout=20.0: sample_path.read_bytes())

    with engine.begin() as conn:
        job_id, _ = db.enqueue(conn, kind="catalogue.import", target_type="catalogue",
                               target_id="gutendex:12345",
                               idempotency_key="catalogue:gutendex:12345")

    with engine.connect() as conn:
        job = db.get_job(conn, job_id)
    catalogue_job.handle(engine, job, settings)

    with engine.connect() as conn:
        works = db.list_all_works(conn)
        assert len(works) == 1
        work = works[0]
        assert work["title"] == "A Catalogue Book"
        assert work["rights_basis"] == "public_domain_us"
        assert db.get_connector(conn, "gutendex")["health_status"] == "ok"
        assert db.active_revision(conn, work["id"]) is None  # not ready yet
        assert db.list_jobs(conn, kind="ingest.revision")["total"] == 1
        uploads = conn.execute(sa.select(db.uploads)).mappings().all()
        assert len(uploads) == 1
        assert uploads[0]["size"] == len(sample_path.read_bytes())


# ---------------------------------------------------------------- admin coverage

def test_catalogue_search_endpoint_shape(settings, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    from services.api.app import create_app
    monkeypatch.setattr(aab_catalogue.gutendex, "fetch_json", lambda url, timeout=20.0: {"results": []})
    monkeypatch.setattr(aab_catalogue.stddev, "fetch_xml", lambda url: "<feed/>")
    monkeypatch.setattr(aab_catalogue.openlibrary, "fetch_json",
                        lambda url, timeout=20.0: {"docs": []})
    monkeypatch.setattr(aab_catalogue.internetarchive, "fetch_json",
                        lambda url, timeout=20.0: {"response": {"docs": []}})
    client = TestClient(create_app(settings))
    r = client.get("/api/v1/catalogue/search", params={"q": "nobody"})
    assert r.status_code == 200
    assert r.json() == {"results": []}
    assert client.get("/api/v1/catalogue/search").status_code == 422
