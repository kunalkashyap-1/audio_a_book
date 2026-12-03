"""Orchestration: OCR a scanned PDF, identify chapters with the LLM, extract the cast.

`parse_scanned_pdf(pdf_path, settings, client, language=...) -> ParsedBook | None`

Flow (with budgets — it must not run through the whole book after a few failures):
  1. OCR pages in windows of `AAB_LLM_SCAN_WINDOW`, feeding the LLM after each window.
  2. Identification budgets: `AAB_LLM_SCAN_MAX_EMPTY` consecutive empty windows and
     `AAB_LLM_SCAN_TIMEOUT_MIN` wall-clock budget both stop the scan ("not till the book
     is over" — unless `AAB_LLM_SCAN_FULL=1`).
  3. If the LLM found chapters, use them; else fall back to rule-based `chapters_from_rules`
     on the (real, OCR'd) text.
  4. Characters: cast from the first `AAB_CHARACTER_SEARCH_LIMIT` pages of OCR text;
     if empty/weak, a base set from web search, merged.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from aab_core import Settings
from aab_ingest import Chapter, ParsedBook
from aab_llm.characters import (LLMCharacter, extract_characters,
                                find_base_characters)
from aab_llm.chapters import (ChapterOut, chapters_from_rules, identify_chapters)
from aab_llm.client import ChatClient
from aab_llm.ocr import OcrError, OcrProvider, ocr_pages, ocr_provider_from_settings, page_count
from aab_llm import websearch

if TYPE_CHECKING:
    from aab_llm.ocr import OcrPage

log = logging.getLogger("aab.llm.parse_scanned")


def _norm(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _title_alts(title: str) -> list[str]:
    """Normalized title, plus variants stripped of leading 'N.' prefixes."""
    alts = [_norm(title)]
    match = re.match(r"^\s*\d+[\.\)\-:]?\s+(.+)$", title or "")
    if match and match.group(1).strip():
        alts.append(_norm(match.group(1)))
    return [a for a in alts if a]


def _iter_pages_from(texts_by_page: dict, after_page: int):
    """Yield pages ≥ after_page in sorted order (works with sparse OCR ranges)."""
    return [page for page in sorted(texts_by_page) if page >= after_page]


def _find_standalone_title_line(title: str, texts_by_page: dict, after_page: int) -> int | None:
    """First page ≥ after_page with a standalone line equal to the chapter title.

    Matches lines like "The Diamond" (book body headings); avoids Contents lines that
    carry a leading "N." prefix by only accepting exact line matches.
    """
    alts = _title_alts(title)
    for page in _iter_pages_from(texts_by_page, after_page):
        for line in _lines(texts_by_page.get(page, "")):
            norm = _norm(line)
            for alt in alts:
                if norm == alt:
                    return page
    return None


def _parse_contents_entries(texts_by_page: dict) -> list[tuple[int, str]]:
    """Chapter entries from a Contents page: [(chapter_number, title), ...].

    Handles both ``1. The Diamond`` (digital text) and a bare ``1.`` followed by the
    title on the next line (common with tesseract). It stops once the TOC stops
    yielding numbered entries, so body pages are never mistaken for a contents page.
    """
    starts = [page for page, text in sorted(texts_by_page.items())
              if "contents" in _norm(text)]
    if not starts:
        return []
    entries: list[tuple[int, str]] = []
    page = min(starts)
    last_page = max(texts_by_page)
    while page <= last_page and page <= min(starts) + 4:
        found = _toc_entries_on_page(texts_by_page.get(page, ""))
        if found:
            entries.extend(found)
        elif entries:
            break
        page += 1
    seen: set[int] = set()
    out: list[tuple[int, str]] = []
    for number, title in entries:
        if number in seen:
            continue
        seen.add(number)
        out.append((number, title))
    return out


_TOC_NUMBER = re.compile(r"^(\d{1,3})\s*[\.\)\-:]?\s*(.*)$")
_HEADING_KEYWORD = re.compile(
    r"^\s*(chapter|ch\.?|part|book|act|section|epilogue|prologue|interlude)\b",
    re.IGNORECASE)


def _toc_entries_on_page(text: str) -> list[tuple[int, str]]:
    lines = _lines(text)
    entries: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        match = _TOC_NUMBER.match(lines[i])
        if not match:
            i += 1
            continue
        number = int(match.group(1))
        title = match.group(2).strip()
        if not title:
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if nxt and not _TOC_NUMBER.match(nxt) and len(nxt) > 2:
                title = nxt
                i += 1
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) > 2 and not re.fullmatch(r"[\d\s\.\-]+", title):
            entries.append((number, title))
        i += 1
    return entries


@dataclass(frozen=True)
class ChapterRef:
    """A chapter heading from the table of contents (number is optional)."""

    number: int | None
    title: str


@dataclass(frozen=True)
class ScannedStructure:
    """Everything known after reading only the front matter."""

    total_pages: int
    refs: list[ChapterRef]
    start_page: int
    front_text: str = ""

    @property
    def titles(self) -> list[str]:
        return [ref.title for ref in self.refs]


@dataclass(frozen=True)
class StreamedChapter:
    ordinal: int
    title: str
    text: str
    start_page: int
    end_page: int


def _title_variants(title: str) -> set[str]:
    variants = set(_title_alts(title))
    match = re.match(
        r"^\s*(?:chapter|part|book|act|section|scene)\s+[\w\d]+\s*[:.\-]?\s*(.+)$",
        title or "", re.IGNORECASE)
    if match and match.group(1).strip():
        variants.add(_norm(match.group(1)))
    return {variant for variant in variants if variant}


def _line_matches_ref(line: str, ref: ChapterRef) -> bool:
    norm = _norm(line)
    if not norm:
        return False
    if norm in _title_variants(ref.title):
        return True
    if ref.number is not None and re.match(
            rf"^\s*(?:chapter|ch\.?)\s*0*{ref.number}\b", line, re.IGNORECASE):
        return True
    return False


def _find_chapter_heading(text: str, ref: ChapterRef, *, top_lines: int = 6) -> int | None:
    """Line index where this chapter starts, or None.

    A chapter normally starts at the top of a page. A heading keyword (``Chapter 7``)
    may also start mid-page; a bare title mid-page is ignored so a POV label or a
    mention in prose cannot split a chapter.
    """
    lines = (text or "").splitlines()
    nonempty = [index for index, line in enumerate(lines) if line.strip()]
    for index in nonempty[:top_lines]:
        if _line_matches_ref(lines[index], ref):
            return index
    for index in nonempty[top_lines:]:
        line = lines[index].strip()
        # A mid-page heading is short and does not read like a sentence.
        if len(line) > 80 or line.endswith((".", ",", ";", "!", "?")):
            continue
        if _HEADING_KEYWORD.match(line) and _line_matches_ref(line, ref):
            return index
    return None


def _split_at(text: str, index: int) -> tuple[str, str]:
    lines = (text or "").splitlines()
    return "\n".join(lines[:index]).strip(), "\n".join(lines[index:]).strip()


def _join_parts(parts: list[str]) -> str:
    return "\n\n".join(part for part in (p.strip() for p in parts) if part)


def detect_structure(pdf_path: str, settings: Settings, client: ChatClient | None,
                     *, language: str = "en",
                     ocr_provider: OcrProvider | None = None
                     ) -> ScannedStructure | None:
    """Read only the front matter: chapter titles + the first chapter's start page.

    Returns None when OCR is unavailable or the structure cannot be found; callers
    then use the legacy full-book path. No LLM call is made when the Contents page
    parses (the common case), so time-to-first-chapter is OCR-bound, not model-bound.
    """
    provider = ocr_provider or ocr_provider_from_settings(settings, language=language)
    if provider is None:
        return None
    total = page_count(pdf_path)
    front_limit = min(total, max(5, int(getattr(settings, "ocr_front_pages", 20) or 20)))
    front = ocr_pages(pdf_path, settings, 1, front_limit, provider)
    texts_by_page = {p.page_number: p.text for p in front if p.text.strip()}
    front_text = "\n\n".join(p.text for p in front if p.text.strip())

    refs = [ChapterRef(number=number, title=title)
            for number, title in _parse_contents_entries(texts_by_page)]
    if not refs and client is not None:
        contents_pages = [p for p, text in texts_by_page.items()
                          if "contents" in _norm(text)]
        window = ([p for p in front if p.page_number <= max(contents_pages) + 1][-6:]
                  if contents_pages else front[:max(5, settings.llm_scan_window)])
        refs = [ChapterRef(number=None, title=entry.title)
                for entry in identify_chapters(window, client, settings,
                                               total_pages=total, language=language)]
    if not refs:
        return None

    start_page = _first_chapter_page(pdf_path, settings, provider, refs[0],
                                     texts_by_page, total, front_limit)
    if start_page is None:
        return None
    return ScannedStructure(total_pages=total, refs=refs, start_page=start_page,
                            front_text=front_text)


def _first_chapter_page(pdf_path: str, settings: Settings, provider: OcrProvider,
                        ref: ChapterRef, texts_by_page: dict[int, str],
                        total: int, front_limit: int) -> int | None:
    contents_pages = [page for page, text in texts_by_page.items()
                      if "contents" in _norm(text)]
    after = max(contents_pages) + 1 if contents_pages else 1
    for page in sorted(texts_by_page):
        if page >= after and _find_chapter_heading(texts_by_page[page], ref) is not None:
            return page
    # The first chapter may sit beyond the front-matter window: scan forward, bounded.
    page = front_limit + 1
    limit = min(total, front_limit + max(20, front_limit))
    batch = max(1, int(getattr(settings, "ocr_batch_pages", 16) or 16))
    while page <= limit:
        batch_end = min(page + batch - 1, limit)
        for item in ocr_pages(pdf_path, settings, page, batch_end, provider):
            if _find_chapter_heading(item.text, ref) is not None:
                return item.page_number
        page = batch_end + 1
    return None


def iter_chapters(pdf_path: str, settings: Settings, structure: ScannedStructure,
                  *, ocr_provider: OcrProvider | None = None,
                  language: str = "en",
                  on_progress: Callable[[int, int], None] | None = None
                  ) -> Iterator[StreamedChapter]:
    """OCR forward and yield each chapter as soon as its boundary is known.

    Only the pages needed for the current chapter are read; later chapters stream in
    as their headings appear. Every title gets a yield (empty when OCR never found
    its heading), so the caller's pre-inserted chapter rows stay aligned.
    """
    provider = ocr_provider or ocr_provider_from_settings(settings, language=language)
    if provider is None:
        raise OcrError("no OCR provider available")
    total = structure.total_pages
    refs = structure.refs
    if not refs:
        return
    batch_size = max(1, int(getattr(settings, "ocr_batch_pages", 16) or 16))
    next_index = 0                 # the next heading we expect to find
    current_ordinal = 0            # the chapter currently being buffered
    current_start = max(1, structure.start_page)
    buffer: list[str] = []
    page = current_start

    while page <= total:
        batch_end = min(page + batch_size - 1, total)
        for item in ocr_pages(pdf_path, settings, page, batch_end, provider):
            pending = item.text
            while next_index < len(refs):
                # Look a couple of titles ahead: OCR can miss one heading, and the
                # following chapter must still be found (the missed one stays empty).
                match_index = None
                for candidate in range(next_index, min(len(refs), next_index + 3)):
                    if _find_chapter_heading(pending, refs[candidate]) is not None:
                        match_index = candidate
                        break
                if match_index is None:
                    break
                head = _find_chapter_heading(pending, refs[match_index])
                before, after = _split_at(pending, head)
                if match_index == current_ordinal:
                    # The heading of the chapter we are already buffering. When it sits
                    # on the start page, the lines above it are page furniture; later,
                    # they are body text and must be kept.
                    if item.page_number != current_start:
                        buffer.append(before)
                else:
                    if match_index == current_ordinal + 1:
                        buffer.append(before)
                    yield StreamedChapter(
                        ordinal=current_ordinal, title=refs[current_ordinal].title,
                        text=_join_parts(buffer), start_page=current_start,
                        end_page=item.page_number)
                    for ordinal in range(current_ordinal + 1, match_index):
                        yield StreamedChapter(ordinal=ordinal, title=refs[ordinal].title,
                                              text="", start_page=item.page_number,
                                              end_page=item.page_number)
                    current_ordinal = match_index
                    current_start = item.page_number
                    buffer = []
                next_index = match_index + 1
                # Drop the heading line itself; keep scanning the rest of the page.
                pending = "\n".join(after.splitlines()[1:]).strip()
            buffer.append(pending)
        if on_progress is not None:
            on_progress(batch_end, total)
        page = batch_end + 1

    yield StreamedChapter(ordinal=current_ordinal, title=refs[current_ordinal].title,
                          text=_join_parts(buffer), start_page=current_start,
                          end_page=total)
    for ordinal in range(current_ordinal + 1, len(refs)):
        yield StreamedChapter(ordinal=ordinal, title=refs[ordinal].title, text="",
                              start_page=total, end_page=total)


def _find_chapter_start(title: str, texts_by_page: dict, after_page: int) -> int | None:
    page = _find_standalone_title_line(title, texts_by_page, after_page)
    if page:
        return page
    # Fallback: a "Chapter N" / "Ch. N" heading line whose text contains the title.
    title_norm = _norm(title)
    for page in _iter_pages_from(texts_by_page, after_page):
        for line in _lines(texts_by_page.get(page, "")):
            if re.match(r"^(chapter|ch\.?)\s+\d+", line, re.IGNORECASE) and title_norm in _norm(line):
                return page
    return None


def _resolve_chapter_starts(entries, texts_by_page, fallback_start=1):
    """Resolve (start_page) for each chapter entry, ordered.

    Deterministic: search the OCR text for the chapter's standalone title line after the
    Contents; fall back to the next page after the previous chapter.
    """
    texts_by_page = {p: t for p, t in texts_by_page.items() if t.strip()}
    contents_pages = [p for p, t in texts_by_page.items() if "contents" in _norm(t)]
    after = max(contents_pages) + 1 if contents_pages else fallback_start
    resolved: list[tuple[str, int]] = []
    for title in entries:
        start = _find_chapter_start(title, texts_by_page, after) or after
        if resolved and start <= resolved[-1][1]:
            start = resolved[-1][1] + 1
        start = max(start, 1)
        resolved.append((title, start))
        after = start + 1
    return resolved


def parse_scanned_pdf(pdf_path: str, settings: Settings, client: ChatClient,
                      *, language: str = "en",
                      ocr_provider: OcrProvider | None = None) -> ParsedBook | None:
    """Parse a scanned PDF via LLM OCR + LLM chapter/cast discovery.

    Returns None when no OCR provider is available (caller falls back to rules).
    """
    provider = ocr_provider or ocr_provider_from_settings(settings, language=language)
    if provider is None:
        return None
    total = page_count(pdf_path)

    pages: list[OcrPage] = []
    found: dict[str, ChapterOut] = {}
    identifying = client is not None
    empty_runs = 0
    window_start = 1
    deadline = time.monotonic() + max(0.0, settings.llm_scan_timeout_min) * 60
    step = max(1, settings.llm_scan_window)

    while window_start <= total:
        window_end = min(window_start + step - 1, total)
        try:
            window = ocr_pages(pdf_path, settings, start=window_start, end=window_end,
                               ocr_provider=provider)
        except OcrError as exc:
            log.warning("OCR failed on pages %d–%d of %s: %s",
                        window_start, window_end, pdf_path, exc)
            window = []
        pages.extend(window)

        if identifying and window:
            entries = identify_chapters(window, client, settings, total_pages=total,
                                        language=language)
            if entries:
                empty_runs = 0
                for entry in entries:
                    found.setdefault(entry.title.casefold(), entry)
                if not settings.llm_scan_full:
                    identifying = False
            else:
                empty_runs += 1
                if empty_runs >= max(1, settings.llm_scan_max_empty) or time.monotonic() > deadline:
                    identifying = False
        window_start = window_end + 1

    texts = [p.text for p in pages]
    texts_by_page = {p.page_number: p.text for p in pages}

    chapters: list[Chapter] = []
    if found:
        llm_titles = [entry.title for entry in found.values()]
        contents_entries = _parse_contents_entries(texts_by_page)
        # Prefer the Contents page (deterministic, more chapters); fall back to LLM titles.
        chapter_titles = [title for _, title in contents_entries] or llm_titles
        resolved = _resolve_chapter_starts(chapter_titles, texts_by_page)
        resolved.sort(key=lambda item: item[1])
        for index, (title, start) in enumerate(resolved):
            if start > total:
                break
            end = resolved[index + 1][1] - 1 if index + 1 < len(resolved) else total
            end = min(max(end, start), total)
            body = "\n\n".join(t for t in texts[start - 1:end] if t.strip())
            if body.strip():
                chapters.append(Chapter(title=title, text=body, confidence=0.9))
    if not chapters:
        # No LLM chapters: rules over the (real, OCR'd) text is the next-best option.
        try:
            chapters = chapters_from_rules("\n\n".join(texts))
        except Exception as exc:
            log.warning("rule-based split on OCR text failed: %s", exc)
            chapters = []

    characters: list[LLMCharacter] = []
    if client is not None:
        sample = "\n\n".join(t for t in texts[:settings.character_search_limit] if t.strip())
        characters = extract_characters(sample, client)
        if not characters:
            # Weak/empty cast from the text → build a base set from web search.
            title = Path(pdf_path).stem
            web_text = websearch.results_text(websearch.search(f"characters {title}", settings))
            characters = find_base_characters(title, web_text, client)

    return ParsedBook(title=None, language=language, chapters=chapters,
                      characters=characters or None)
