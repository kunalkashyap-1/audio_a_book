"""Scanned-PDF OCR end to end: render -> tesseract/vision -> chapters -> ready work.

Requires poppler (``pdftoppm``/``pdfinfo``), tesseract and ImageMagick to build the
fixture. The test is skipped elsewhere; the deterministic parsers and the OCR windowing
logic are covered without those system tools in ``test_llm_ocr.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import aab_db as db
from aab_jobs import drain
from services.api.app import create_app
from services.worker.worker.main import HANDLERS

pytestmark = pytest.mark.skipif(
    not all(shutil.which(binary) for binary in ("magick", "pdftoppm", "pdfinfo", "tesseract")),
    reason="scanned-PDF test needs ImageMagick, poppler and tesseract",
)

PAGE_ONE = (
    "CHAPTER ONE\n\n"
    "The rain had stopped by noon and the path behind the cottage was soft underfoot. "
    "Elizabeth walked without hurrying because the morning had already asked enough of her. "
    "Darcy followed at a distance carrying the folder he had brought from the city.\n\n"
    "CHAPTER TWO\n\n"
    "Neither of them spoke until the orchard came into view grey and quiet and waiting. "
    "The gate swung open on its old hinge and the dog ran ahead through the wet grass."
)


def _font() -> str:
    result = subprocess.run(
        ["fc-match", "-f", "%{file}", "Noto Sans"], capture_output=True, text=True)
    return result.stdout.strip() or "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def scanned_pdf(tmp_path: Path, text: str = PAGE_ONE) -> bytes:
    png = tmp_path / "page.png"
    pdf = tmp_path / "scanned.pdf"
    subprocess.run(
        ["magick", "-background", "white", "-fill", "black", "-font", _font(),
         "-pointsize", "36", "-size", "1060x1600", f"caption:{text}", str(png)],
        check=True, capture_output=True,
    )
    subprocess.run(["magick", str(png), str(pdf)], check=True, capture_output=True)
    return pdf.read_bytes()


def _wer(expected: str, actual: str) -> float:
    import difflib

    want = expected.lower().split()
    got = actual.lower().split()
    matcher = difflib.SequenceMatcher(a=want, b=got)
    edits = sum(max(i2 - i1, j2 - j1)
                for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")
    return edits / max(1, len(want))


def test_scanned_pdf_is_ocred_and_ingested(settings, tmp_path) -> None:
    content = scanned_pdf(tmp_path)
    client = TestClient(create_app(settings))
    response = client.post(
        "/api/v1/books",
        files={"file": ("scanned.pdf", content, "application/pdf")},
        data={"title": "Scanned Book", "rights_basis": "public_domain_us"},
    )
    assert response.status_code == 201, response.text
    book_id = response.json()["book_id"]

    drain(client.app.state.engine, "w_scan", HANDLERS, client.app.state.settings)

    detail = client.get(f"/api/v1/books/{book_id}").json()
    assert detail["work"]["status"] == "ready", detail.get("error")
    assert detail["error"] is None
    assert len(detail["chapters"]) >= 2

    with client.app.state.engine.connect() as conn:
        chapters = db.list_chapters(conn, book_id)
        text = "\n".join(
            block["text"]
            for chapter in chapters
            for block in db.chapter_blocks(conn, chapter["id"])
        )
    assert "elizabeth" in text.lower()
    assert "orchard" in text.lower()
    # The WER target from the Phase 7 gate is < 15% on a clean scanned sample.
    assert _wer(PAGE_ONE, text) < 0.15
