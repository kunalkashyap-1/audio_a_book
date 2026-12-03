"""End-to-end format coverage: upload every supported book type and ingest it.

The unit tests in ``test_ingest.py`` cover parsing in isolation; this file drives the same
files through the HTTP upload endpoint and the real worker handlers, which is the path a
user exercises from the web app.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from aab_jobs import drain
from services.api.app import create_app
from services.worker.worker.main import HANDLERS

from builders import (
    JPEG_BYTES,
    PROSE,
    docx_book_bytes,
    epub_bytes,
    html_bytes,
    markdown_bytes,
    pdf_book_bytes,
    text_bytes,
)

PDF_MIME = "application/pdf"
DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def run_jobs(client: TestClient) -> None:
    state = client.app.state
    drain(state.engine, "w_formats", HANDLERS, state.settings)


def upload(client: TestClient, filename: str, content: bytes, mime: str, *,
           title: str = "Format Book", description: str = "") -> dict:
    response = client.post(
        "/api/v1/books",
        files={"file": (filename, content, mime)},
        data={"title": title, "rights_basis": "public_domain_us",
              "description": description},
    )
    assert response.status_code == 201, response.text
    return response.json()


CASES = [
    ("novel.txt", text_bytes("Format Book"), "text/plain", 2),
    ("novel.md", markdown_bytes("Format Book"), "text/markdown", 2),
    ("novel.html", html_bytes("Format Book"), "text/html", 2),
    ("novel.epub", epub_bytes("Format Book"), "application/epub+zip", 2),
    ("novel.docx", docx_book_bytes(), DOCX_MIME, 2),
    ("novel.pdf", pdf_book_bytes(), PDF_MIME, 1),
]


@pytest.mark.parametrize("filename,content,mime,min_chapters", CASES)
def test_every_supported_format_uploads_and_ingests(
    settings, filename, content, mime, min_chapters,
) -> None:
    client = make_client(settings)
    result = upload(client, filename, content, mime)
    run_jobs(client)

    detail = client.get(f"/api/v1/books/{result['book_id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["work"]["status"] == "ready", body.get("error")
    assert body["error"] is None
    assert len(body["chapters"]) >= min_chapters
    assert sum(chapter["word_count"] for chapter in body["chapters"]) > 100
    assert all(chapter["status"] != "empty" for chapter in body["chapters"])

    listing = client.get("/api/v1/books").json()
    summary = next(item for item in listing["items"] if item["id"] == result["book_id"])
    assert summary["chapters"] == len(body["chapters"])
    assert summary["word_count"] > 100
    assert summary["created_at"]


def test_epub_cover_is_cached_and_served(settings) -> None:
    client = make_client(settings)
    result = upload(
        client,
        "covered.epub",
        epub_bytes("Covered Book", cover=JPEG_BYTES),
        "application/epub+zip",
        title="Covered Book",
        description="A short summary that should appear on the catalogue card.",
    )
    run_jobs(client)

    detail = client.get(f"/api/v1/books/{result['book_id']}").json()
    assert detail["work"]["status"] == "ready"
    cover_url = detail["work"]["cover_url"]
    assert cover_url == f"/media/books/{result['book_id']}/cover.jpg"

    image = client.get(cover_url)
    assert image.status_code == 200
    assert image.content == JPEG_BYTES

    listing = client.get("/api/v1/books").json()
    summary = next(item for item in listing["items"] if item["id"] == result["book_id"])
    assert summary["cover_url"] == cover_url
    assert summary["description"].startswith("A short summary")


def test_uploaded_description_is_stored(settings) -> None:
    client = make_client(settings)
    result = upload(
        client, "described.txt", text_bytes("Described"), "text/plain",
        title="Described", description="  Stored on the work row.  ",
    )
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{result['book_id']}").json()
    assert detail["work"]["description"] == "Stored on the work row."


@pytest.mark.parametrize("filename", ["novel.mobi", "novel.azw", "novel.azw3"])
def test_kindle_formats_are_rejected_with_a_conversion_hint(settings, filename) -> None:
    client = make_client(settings)
    response = client.post(
        "/api/v1/books",
        files={"file": (filename, b"MZfake", "application/octet-stream")},
        data={"title": "Kindle"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_input"
    assert "epub" in body["message"].lower()


def test_epub_without_container_is_rejected(settings) -> None:
    client = make_client(settings)
    response = client.post(
        "/api/v1/books",
        files={"file": ("broken.epub", b"PK\x03\x04not-a-real-epub", "application/epub+zip")},
        data={"title": "Broken"},
    )
    assert response.status_code == 201
    run_jobs(client)
    listing = client.get("/api/v1/books").json()
    broken = next(item for item in listing["items"] if item["title"] == "Broken")
    detail = client.get(f"/api/v1/books/{broken['id']}").json()
    assert detail["work"]["status"] == "failed"
    assert "epub" in (detail["error"] or "").lower()


def test_builders_produce_distinct_formats() -> None:
    """Guard the fixtures themselves: a broken builder would hide a format regression."""
    assert text_bytes("T").startswith(b"Chapter One")
    assert b"<html>" in html_bytes("T")
    assert b"## Chapter One" in markdown_bytes("T")
    assert docx_book_bytes()[:4] == b"PK\x03\x04"
    assert epub_bytes("T")[:4] == b"PK\x03\x04"
    assert pdf_book_bytes().startswith(b"%PDF-")
    assert len(PROSE.split()) > 120


def test_epub_embedded_language_overrides_the_upload_form(settings) -> None:
    """dc:language is the book's own metadata; the upload form is only a fallback."""
    client = make_client(settings)
    response = client.post(
        "/api/v1/books",
        files={"file": ("idioma.epub", epub_bytes("Idioma", language="es-MX"),
                        "application/epub+zip")},
        data={"title": "Idioma", "rights_basis": "public_domain_us", "language": "en"},
    )
    assert response.status_code == 201, response.text
    run_jobs(client)
    detail = client.get(f"/api/v1/books/{response.json()['book_id']}").json()
    assert detail["work"]["language"] == "es"
    assert detail["work"]["status"] == "ready"
