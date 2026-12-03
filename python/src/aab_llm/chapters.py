"""LLM-based chapter identification, with a rule-based fallback.

`identify_chapters(window, client, settings)` asks the model to list the chapters in a
5-page OCR window: `{"title", "start_page", "quotes"}` as strict JSON. Windows are
scanned with budgets (`AAB_LLM_SCAN_MAX_EMPTY`, `AAB_LLM_SCAN_TIMEOUT_MIN`); when the
LLM cannot help, callers fall back to `chapters_from_rules()` (the classic splitter).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from aab_core import Paused
from aab_ingest import Chapter, split_chapters
from aab_llm.client import ChatClient

log = logging.getLogger("aab.llm.chapters")

CHAPTERS_PROMPT = """You are an expert at reading book chapters from plain text. Below is the text of a book with page numbers.
List every chapter/section heading that appears in order, with the page number where it starts.
Return ONLY a JSON array of objects: {"title": "the full heading text", "start_page": 3, "quotes": "a short memorable excerpt that proves the chapter starts"}.
Exclude the book title, cover, copyright, contents page, front matter. Include real chapter headings like "Chapter 1: The Storm" or "1. The Diamond".
"""

# Heading words by language. The model reads the book's language, so the few-shot
# examples must not imply that only English headings count.
_HEADING_EXAMPLES = {
    "es": ["Capítulo 1: La tormenta", "1. El diamante"],
    "fr": ["Chapitre 1 : La tempête", "1. Le diamant"],
    "de": ["Kapitel 1: Der Sturm", "1. Der Diamant"],
    "it": ["Capitolo 1: La tempesta", "1. Il diamante"],
    "pt": ["Capítulo 1: A tempestade", "1. O diamante"],
    "nl": ["Hoofdstuk 1: De storm", "1. De diamant"],
    "ru": ["Глава 1: Буря", "1. Алмаз"],
    "pl": ["Rozdział 1: Burza", "1. Diament"],
    "tr": ["Bölüm 1: Fırtına", "1. Elmas"],
    "hi": ["अध्याय 1: तूफ़ान", "1. हीरा"],
    "ja": ["第1章 嵐", "1. ダイヤモンド"],
    "zh": ["第一章 暴风雨", "1. 钻石"],
    "ko": ["제1장 폭풍", "1. 다이아몬드"],
    "ar": ["الفصل 1: العاصفة", "1. الماسة"],
}


def chapters_prompt(language: str | None) -> str:
    base = (language or "en").split("-", 1)[0].lower()
    examples = _HEADING_EXAMPLES.get(base)
    if not examples:
        return CHAPTERS_PROMPT
    return (CHAPTERS_PROMPT
            + "\nThe book is written in a non-English language; headings may use that "
              "language's numbering words. Examples: "
            + " or ".join(f'"{example}"' for example in examples) + ".\n")

@dataclass
class ChapterOut:
    title: str
    start_page: int
    end_page: int = 0
    confidence: float = 0.9
    quotes: str | None = None


def _start_page(entry: dict, first: int, last: int) -> int:
    for key in ("start_page", "page", "start", "p", "page_num"):
        value = entry.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return min(last, max(first, value))
    return 0


def identify_chapters(window, client: ChatClient, settings, total_pages: int | None = None,
                      *, language: str | None = None):
    """Ask the LLM for chapter entries in this OCR window; returns possibly-empty list.

    Returns [] on any failure (model error, invalid JSON, empty window): callers treat
    that as "not identified yet" and continue per their budget.
    """
    if client is None or not window:
        return []
    first, last = window[0].page_number, window[-1].page_number
    text = "\n\n".join(f"[Page {p.page_number}]\n{p.text}" for p in window)
    prompt = chapters_prompt(language) + "\n\n" + text
    try:
        entries = client.chat_json(prompt, options={"temperature": 0})
    except Paused:
        raise
    except Exception as exc:
        log.warning("chapter identification failed on pages %d–%d: %s",
                    first, last, exc)
        return []
    if not isinstance(entries, list):
        log.warning("chapter identification returned non-list JSON on pages %d–%d",
                    first, last)
        return []
    out = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip()
        start = _start_page(entry, first, last)
        if not title or not start:
            continue
        out.append(ChapterOut(
            title=title, start_page=start,
            quotes=str(entry.get("quotes") or "").strip()[:300] or None,
        ))
    return out


def fill_chapter_ranges(found: dict[str, ChapterOut], total_pages: int) -> list[ChapterOut]:
    """Sort by start page; fill each chapter's end (inclusive) from the next start."""
    out = sorted(found.values(), key=lambda c: c.start_page)
    for index, chapter in enumerate(out):
        chapter.end_page = (out[index + 1].start_page - 1
                            if index + 1 < len(out) else total_pages)
    return out


def chapters_from_rules(text: str) -> list[Chapter]:
    """Classic rule-based split (used when the LLM cannot identify chapters)."""
    return split_chapters(text)


def chapters_are_weak(chapters) -> bool:
    """True when the rule-based parse is too weak for this to have been a real book:
    empty, or everything came back as a low-confidence fallback chunk."""
    return not chapters or all(c.confidence <= 0.3 for c in chapters)
