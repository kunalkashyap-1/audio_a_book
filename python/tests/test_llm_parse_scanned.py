"""parse_scanned_pdf orchestration (aab_llm.parse_scanned) with stubbed OCR/LLM/web."""

from __future__ import annotations

import dataclasses

from aab_llm.ocr import OcrPage
from aab_llm.parse_scanned import parse_scanned_pdf
from aab_llm.websearch import SearchResult

PAGES = 5
TEXTS = {n: f"page {n} text" for n in range(1, PAGES + 1)}


def fake_ocr_pages(pdf_path, settings, start=1, end=None, ocr_provider=None):
    end = PAGES if end is None else min(end, PAGES)
    return [OcrPage(n, None, TEXTS[n]) for n in range(start, end + 1)]


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        return self.responses.pop(0) if self.responses else []


def _patched(monkeypatch):
    monkeypatch.setattr("aab_llm.parse_scanned.ocr_provider_from_settings", lambda s, **kwargs: True)
    monkeypatch.setattr("aab_llm.parse_scanned.page_count", lambda p: PAGES)
    monkeypatch.setattr("aab_llm.parse_scanned.ocr_pages", fake_ocr_pages)


def test_parse_scanned_pdf_llm_chapters(settings, monkeypatch):
    """LLM-identified chapters; start pages resolved deterministically (no standalone titles)."""
    settings = dataclasses.replace(settings, llm_scan_window=2, llm_scan_max_empty=2,
                                   llm_scan_full=True, character_search_limit=2)
    _patched(monkeypatch)
    client = FakeClient([
        [{"title": "Chapter One", "start_page": 2}],
        [{"title": "Chapter Two", "start_page": 4}],
        [],  # window 3 (page 5): nothing
    ])
    book = parse_scanned_pdf("/fake.pdf", settings, client)
    assert [c.title for c in book.chapters] == ["Chapter One", "Chapter Two"]
    # Deterministic resolution: the titles don't appear as standalone lines, so
    # chapters are sequential — Chapter One from page 1, Chapter Two from page 2.
    assert book.chapters[0].text == "page 1 text"
    assert book.chapters[1].text == (
        "page 2 text\n\npage 3 text\n\npage 4 text\n\npage 5 text")


def test_parse_scanned_pdf_contents_page_resolution(settings, monkeypatch):
    """Chapter start pages come from the real title lines, not the Contents page."""
    settings = dataclasses.replace(settings, llm_scan_window=5, llm_scan_max_empty=2,
                                   llm_scan_full=False, character_search_limit=2)
    _patched(monkeypatch)

    def fake_ocr(pdf_path, settings, start=1, end=None, ocr_provider=None):
        texts = {
            4: "Contents\n\n1. The Diamond\n2. The Hunter\n3. The Hunter\n",
            5: "The Diamond\n\nChapter 1\nThe Diamond\n\nBody of chapter one.\n",
        }
        return [OcrPage(n, None, texts.get(n, f"page {n} text"))
                for n in range(start, end + 1)]

    monkeypatch.setattr("aab_llm.parse_scanned.ocr_pages", fake_ocr)
    monkeypatch.setattr("aab_llm.parse_scanned.page_count", lambda p: 5)
    client = FakeClient([[{"title": "The Diamond", "start_page": 1}]])
    book = parse_scanned_pdf("/fake.pdf", settings, client)
    assert [c.title for c in book.chapters] == ["The Diamond"]
    # Starts at the real body line on page 5, not the Contents page (4).
    assert book.chapters[0].text.startswith("The Diamond")


def test_parse_scanned_pdf_stops_after_empty_windows(settings, monkeypatch):
    """Budget: 2 consecutive empty windows stop the scan; rules fall back on OCR text.

    Client calls: window1 ([]), window2 ([]), then the characters prompt.
    """
    settings = dataclasses.replace(settings, llm_scan_window=2, llm_scan_max_empty=2,
                                   llm_scan_full=False, character_search_limit=2)
    _patched(monkeypatch)
    client = FakeClient([[], [], [{"name": "Zade", "role": "protagonist"}]])
    book = parse_scanned_pdf("/fake.pdf", settings, client)
    assert client.calls == 3  # 2 identify windows + 1 characters call
    # LLM found no chapters → rules over the (plain) OCR text produce a fallback chapter.
    assert [c.title for c in book.chapters] == ["Part 1"]
    assert [c.name for c in (book.characters or [])] == ["Zade"]


def test_parse_scanned_pdf_characters_from_web_base(settings, monkeypatch):
    settings = dataclasses.replace(settings, llm_scan_window=2, llm_scan_max_empty=2,
                                   character_search_limit=2)
    _patched(monkeypatch)
    monkeypatch.setattr("aab_llm.websearch.search",
                        lambda query, s, limit=None: [SearchResult("Adeline", "u", "snip")])
    monkeypatch.setattr("aab_llm.websearch.results_text", lambda results, limit=5: "Adeline snip")
    client = FakeClient([[], [], [], [{"name": "Zade"}]])
    book = parse_scanned_pdf("/fake.pdf", settings, client)
    assert [c.name for c in book.characters] == ["Zade"]


def test_parse_scanned_pdf_no_ocr_provider(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.parse_scanned.ocr_provider_from_settings", lambda s, **kwargs: None)
    assert parse_scanned_pdf("/fake.pdf", settings, FakeClient([])) is None


def test_find_standalone_title_line_sparse_pages():
    """Sparse OCR ranges (e.g. pages 12–16) still resolve the real body start (page 13)."""
    from aab_llm.parse_scanned import _find_standalone_title_line

    texts = {
        12: "text of page 12\n",
        13: "Chapter 1\nThe Diamond\n\nS mell, the first of my senses.\n",
        14: "text of page 14\n",
    }
    assert _find_standalone_title_line("The Diamond", texts, 5) == 13
    assert _find_standalone_title_line("The Hunter", texts, 5) is None


# ---------------------------------------------------------------- progressive ingest

BOOK_PAGES = {
    1: "Hunting Adeline\nHD Carlton",
    4: "Contents\n\n1. The Diamond\n2. The Hunter\n3. The Prey\n",
    5: (
        "Chapter 1\nThe Diamond\n\nBody one.\n\n"
        "Chapter 2\nThe Hunter\n\nBody two.\n\n"
        "Chapter 3\nThe Prey\n\nBody three."
    ),
}


def _structure_ocr(monkeypatch, pages: dict[int, str], total: int):
    calls: list[tuple[int, int]] = []

    def fake_ocr(pdf_path, settings, start=1, end=None, ocr_provider=None):
        end = total if end is None else min(end, total)
        calls.append((start, end))
        return [OcrPage(n, None, pages.get(n, "")) for n in range(start, end + 1)]

    monkeypatch.setattr("aab_llm.parse_scanned.ocr_pages", fake_ocr)
    monkeypatch.setattr("aab_llm.parse_scanned.page_count", lambda p: total)
    monkeypatch.setattr("aab_llm.parse_scanned.ocr_provider_from_settings", lambda s, **kwargs: True)
    return calls


def test_toc_entries_pair_split_number_and_title():
    """tesseract often puts "1." and the title on separate lines; pdftotext does not."""
    from aab_llm.parse_scanned import _toc_entries_on_page

    assert _toc_entries_on_page("Contents\n\n1.\nThe Diamond\n2. The Hunter\n") == [
        (1, "The Diamond"), (2, "The Hunter")]


def test_detect_structure_reads_front_matter_only(settings, monkeypatch):
    from aab_llm.parse_scanned import detect_structure

    calls = _structure_ocr(monkeypatch, BOOK_PAGES, total=5)
    structure = detect_structure("/fake.pdf", settings, client=None)
    assert structure is not None
    assert structure.titles == ["The Diamond", "The Hunter", "The Prey"]
    assert structure.start_page == 5
    assert structure.total_pages == 5
    assert calls == [(1, 5)]  # one front-matter window, no full-book scan


def test_iter_chapters_streams_in_order(settings, monkeypatch):
    from aab_llm.parse_scanned import ChapterRef, ScannedStructure, iter_chapters

    _structure_ocr(monkeypatch, BOOK_PAGES, total=5)
    structure = ScannedStructure(
        total_pages=5,
        refs=[ChapterRef(1, "The Diamond"), ChapterRef(2, "The Hunter"),
              ChapterRef(3, "The Prey")],
        start_page=5,
    )
    progress: list[tuple[int, int]] = []
    chapters = list(iter_chapters("/fake.pdf", settings, structure,
                                  on_progress=lambda done, total: progress.append((done, total))))
    assert [c.ordinal for c in chapters] == [0, 1, 2]
    assert [c.title for c in chapters] == ["The Diamond", "The Hunter", "The Prey"]
    assert "Body one." in chapters[0].text and "Body two." not in chapters[0].text
    assert "Body two." in chapters[1].text and "Body three." not in chapters[1].text
    assert "Body three." in chapters[2].text
    assert progress == [(5, 5)]


def test_iter_chapters_keeps_text_when_first_heading_is_garbled(settings, monkeypatch):
    from aab_llm.parse_scanned import ChapterRef, ScannedStructure, iter_chapters

    pages = {
        1: "D1amond\n\nBody one text that OCR kept.",
        2: "Chapter 2\nThe Hunter\n\nBody two.",
    }
    _structure_ocr(monkeypatch, pages, total=2)
    structure = ScannedStructure(
        total_pages=2,
        refs=[ChapterRef(1, "The Diamond"), ChapterRef(2, "The Hunter")],
        start_page=1,
    )
    chapters = list(iter_chapters("/fake.pdf", settings, structure))
    assert "Body one text" in chapters[0].text
    assert "Body two." in chapters[1].text


def test_iter_chapters_skips_a_missing_heading(settings, monkeypatch):
    """A heading tesseract never saw leaves its chapter empty, not the rest of the book."""
    from aab_llm.parse_scanned import ChapterRef, ScannedStructure, iter_chapters

    pages = {
        1: "Chapter 1\nThe Diamond\n\nBody one.",
        3: "Chapter 3\nThe Prey\n\nBody three.",
    }
    _structure_ocr(monkeypatch, pages, total=3)
    structure = ScannedStructure(
        total_pages=3,
        refs=[ChapterRef(1, "The Diamond"), ChapterRef(2, "The Hunter"),
              ChapterRef(3, "The Prey")],
        start_page=1,
    )
    chapters = list(iter_chapters("/fake.pdf", settings, structure))
    assert [c.ordinal for c in chapters] == [0, 1, 2]
    assert "Body one." in chapters[0].text
    assert chapters[1].text == ""
    assert "Body three." in chapters[2].text
