"""OCR pipeline (aab_llm.ocr): windowing, providers, and real pdftoppm rendering."""

from __future__ import annotations

import dataclasses
import shutil

import pytest

from aab_llm.ocr import (OcrError, OllamaOcrProvider, TesseractOcrProvider,
                         ocr_provider_from_settings, ocr_pages, page_count, render_page)
from test_ingest import _pdf_bytes


class StubOcr:
    def __init__(self):
        self.requests = []

    def ocr_page(self, pdf_path, page_number):
        self.requests.append(page_number)
        return f"text of page {page_number}"


def test_ocr_pages_windows(settings, tmp_path, monkeypatch):
    monkeypatch.setattr("aab_llm.ocr.page_count", lambda p: 5)
    stub = StubOcr()
    pages = ocr_pages("/fake.pdf", settings, start=2, end=4, ocr_provider=stub)
    assert [p.page_number for p in pages] == [2, 3, 4]
    assert pages[0].text == "text of page 2"
    # Pages run in parallel by default; results keep page order even when the
    # provider is called out of order.
    assert sorted(stub.requests) == [2, 3, 4]


def test_ocr_pages_sequential_with_one_worker(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.ocr.page_count", lambda p: 5)
    stub = StubOcr()
    pages = ocr_pages("/fake.pdf", settings, start=2, end=4, ocr_provider=stub,
                      workers=1)
    assert [p.page_number for p in pages] == [2, 3, 4]
    assert stub.requests == [2, 3, 4]


def test_ocr_pages_end_defaults_to_total(settings, tmp_path, monkeypatch):
    monkeypatch.setattr("aab_llm.ocr.page_count", lambda p: 3)
    stub = StubOcr()
    pages = ocr_pages("/fake.pdf", settings, ocr_provider=stub)
    assert [p.page_number for p in pages] == [1, 2, 3]


def test_ocr_pages_no_provider(settings):
    settings = dataclasses.replace(settings, ocr_provider="none")
    with pytest.raises(OcrError):
        ocr_pages("/fake.pdf", settings, ocr_provider=None)


def test_ocr_provider_from_settings_none(settings):
    assert ocr_provider_from_settings(dataclasses.replace(settings, ocr_provider="none")) is None


def test_ocr_provider_from_settings_ollama(settings, monkeypatch):
    class FakeProvider:
        def is_available(self):
            return True

    monkeypatch.setattr("aab_llm.ocr.provider_from_settings", lambda s: FakeProvider())
    settings = dataclasses.replace(settings, ocr_provider="ollama")
    assert isinstance(ocr_provider_from_settings(settings), OllamaOcrProvider)


def test_ocr_provider_auto_prefers_tesseract(settings, monkeypatch):
    class FakeProvider:
        def is_available(self):
            return True

    monkeypatch.setattr("aab_llm.ocr.provider_from_settings", lambda s: FakeProvider())
    if shutil.which("tesseract"):
        # tesseract is ~100x faster than vision for the same page and is good enough
        # for chapter boundaries; the vision model stays available via AAB_OCR_PROVIDER.
        assert isinstance(ocr_provider_from_settings(settings), TesseractOcrProvider)


def test_ocr_provider_tesseract(settings, monkeypatch):
    settings = dataclasses.replace(settings, ocr_provider="tesseract")
    if shutil.which("tesseract"):
        assert isinstance(ocr_provider_from_settings(settings), TesseractOcrProvider)
    else:
        assert ocr_provider_from_settings(settings) is None


def test_ocr_provider_auto_falls_back_to_tesseract(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.ocr.provider_from_settings", lambda s: None)
    if shutil.which("tesseract"):
        assert isinstance(ocr_provider_from_settings(settings), TesseractOcrProvider)


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="pdftoppm not installed")
def test_page_count_and_render(settings, tmp_path):
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(_pdf_bytes("This is a sample page text."))
    assert page_count(str(pdf)) == 1
    image = render_page(str(pdf), 1)
    assert image.exists()


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="pdftoppm not installed")
def test_ollama_ocr_provider_sends_image_and_returns_text(settings, tmp_path):
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(_pdf_bytes("Hello OCR text."))

    class FakeProvider:
        timeout = 120.0

        def __init__(self):
            self.calls = []

        def chat(self, messages, timeout=None, options=None):
            self.calls.append(messages)
            return "  OCR TEXT  "

    provider = FakeProvider()
    text = OllamaOcrProvider(provider).ocr_page(str(pdf), 1)
    assert text == "OCR TEXT"
    assert provider.calls[0][0]["images"]


def test_tesseract_uses_the_book_language_traineddata():
    assert TesseractOcrProvider()._language == "eng"
    assert TesseractOcrProvider(language="es")._language == "spa"
    assert TesseractOcrProvider(language="zh-Hans")._language == "chi_sim"
    assert TesseractOcrProvider(language="ru")._language == "rus"
    # Unknown languages fall back to English traineddata rather than crashing.
    assert TesseractOcrProvider(language="xx")._language == "eng"
