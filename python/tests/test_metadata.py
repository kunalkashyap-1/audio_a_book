"""Per-format metadata extraction and the upload preview endpoint."""

from __future__ import annotations

import dataclasses
import io
import shutil
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aab_ingest import extract_metadata
from services.api.app import create_app
from test_ingest import _pdf_bytes

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"
SECRET = "test-jwt-secret-at-least-32-bytes-long!!"


def _epub() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml",
                         "<?xml version='1.0'?>"
                         "<container xmlns='urn:oasis:names:tc:opendocument:xmlns:container'>"
                         "<rootfiles><rootfile full-path='OEBPS/content.opf' "
                         "media-type='application/oebps-package+xml'/></rootfiles></container>")
        archive.writestr("OEBPS/content.opf", """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Embedded Title</dc:title>
    <dc:creator>Embedded Author</dc:creator>
    <dc:description>Embedded description</dc:description>
    <dc:language>fr</dc:language>
    <meta name="cover" content="cover"/>
  </metadata>
  <manifest>
    <item id="cover" href="cover.png" media-type="image/png"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>""")
        archive.writestr("OEBPS/cover.png", b"\x89PNG\r\n\x1a\ncover")
        archive.writestr("OEBPS/ch1.xhtml",
                         "<html><body><h1>One</h1><p>" + "word " * 60 + "</p></body></html>")
    return out.getvalue()


def _docx() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml",
                         "<w:document xmlns:w='http://schemas.openxmlformats.org/"
                         "wordprocessingml/2006/main'><w:body><w:p><w:r><w:t>Hi</w:t>"
                         "</w:r></w:p></w:body></w:document>")
        archive.writestr("docProps/core.xml",
                         "<cp:coreProperties xmlns:cp='http://schemas.openxmlformats.org/"
                         "package/2006/metadata/core-properties' "
                         "xmlns:dc='http://purl.org/dc/elements/1.1/'>"
                         "<dc:title>Doc Title</dc:title><dc:creator>Doc Author</dc:creator>"
                         "<dc:description>Doc Description</dc:description>"
                         "<dc:language>de</dc:language></cp:coreProperties>")
        archive.writestr("word/media/image1.png", b"\x89PNG\r\n\x1a\nimage")
    return out.getvalue()


def test_html_metadata() -> None:
    meta = extract_metadata(
        "a.html",
        b"<html><head><title>Hi &amp; Bye</title>"
        b"<meta name='author' content='Me'>"
        b"<meta name='description' content='A page'></head></html>")
    assert meta.title == "Hi & Bye"
    assert meta.author == "Me"
    assert meta.description == "A page"


def test_markdown_heading_and_plain_text() -> None:
    assert extract_metadata("a.md", b"# The Book\n\ntext").title == "The Book"
    plain = extract_metadata("my_great_book.txt", b"just text")
    assert plain.title is None  # the upload form prefills from the file name


def test_epub_metadata_and_cover() -> None:
    meta = extract_metadata("book.epub", _epub())
    assert meta.title == "Embedded Title"
    assert meta.author == "Embedded Author"
    assert meta.description == "Embedded description"
    assert meta.language == "fr"
    assert meta.cover and meta.cover[1] == "image/png"


def test_docx_metadata_and_first_image() -> None:
    meta = extract_metadata("book.docx", _docx())
    assert meta.title == "Doc Title"
    assert meta.author == "Doc Author"
    assert meta.description == "Doc Description"
    assert meta.language == "de"
    assert meta.cover and meta.cover[0].startswith(b"\x89PNG")


def test_pdf_info_metadata() -> None:
    pdf = b"%PDF-1.4\n/Title (My Book)\n/Author (Jane)\n/Subject (A tale)\n%%EOF"
    meta = extract_metadata("book.pdf", pdf)
    assert meta.title == "My Book"
    assert meta.author == "Jane"
    assert meta.description == "A tale"


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="pdftoppm not installed")
def test_pdf_cover_renders_first_page() -> None:
    meta = extract_metadata("book.pdf", _pdf_bytes("A page with a cover."))
    assert meta.cover and meta.cover[1] == "image/png"
    assert meta.cover[0].startswith(b"\x89PNG")


def test_inspect_endpoint_previews_metadata(settings) -> None:
    client = TestClient(create_app(dataclasses.replace(settings, jwt_secret=SECRET)))
    registered = client.post("/api/v1/auth/register",
                             json={"email": "reader@example.com",
                                   "password": "password1234"}).json()
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    response = client.post(
        "/api/v1/books/inspect", headers=headers,
        files={"file": ("book.docx", _docx(),
                        "application/vnd.openxmlformats-officedocument."
                        "wordprocessingml.document")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "Doc Title"
    assert body["author"] == "Doc Author"
    assert body["description"] == "Doc Description"
    assert body["language"] == "de"
    assert body["cover_data_url"].startswith("data:image/png;base64,")

    # Nothing was stored by an inspect call.
    assert client.get("/api/v1/books", headers=headers).json()["total"] == 0
