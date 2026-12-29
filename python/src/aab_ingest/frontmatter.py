"""Find where a book's body starts, before chapter splitting.

The rule-based splitter treats any short all-caps line as a heading. That is useful
for OCR, but it also turns a title page, a table of contents and publisher ads into
"chapters" and lets the surrounding junk be read aloud.

This module finds the first real chapter, or the first sustained prose when the book
has no chapter headings, and returns its line index. It never rewrites the text: the
existing per-chapter hygiene still removes page furniture and records it in the diff
log. The result is deliberately fail-open; if a confident boundary is not found, or
trimming would discard most of the book, the original text is kept.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .hygiene import page_furniture_lines

_Heading = Callable[[str], bool]

# Front-matter labels, not content. Authorial prefaces/forewords/introductions are
# treated as front matter by policy; prologues and epilogues are content.
_FRONT_MATTER = re.compile(
    r"^(?:contents|table of contents|illustrations|list of illustrations|"
    r"preface|foreword|introduction|dedication|epigraph|acknowledg|"
    r"copyright|title page|half title|also by|other books|about the author|"
    r"transcriber|frontispiece|by the same author|free gift|newsletter)\b",
    re.I,
)
_TOC_HEADING = re.compile(r"^(?:contents|table of contents)\s*:?\s*$", re.I)
_SENTENCE_END = re.compile(r"[.!?][\"'”’)]?$")
_DOT_LEADER = re.compile(r"\.{2,}\s*\d+\s*$")
_NUMERIC = re.compile(r"^[\divxlcdm.\-–—\s]+$", re.I)

# Standard Ebooks ships a licence paragraph before the title page and an
# "Uncopyright" section after the book. Neither is content.
_STANDARD_EBOOKS = re.compile(
    r"This ebook is the product of many hours.*?standardebooks\.org\.",
    re.S | re.I,
)
_UNCOPYRIGHT = re.compile(r"\n\s*Uncopyright\s*(?:\n|$)", re.I)

MIN_BODY_WORDS = 40
MIN_PROSE_WORDS = 25
MIN_REMAINING_WORDS = 200
MAX_DROP_FRACTION = 0.40
# How far past a front-matter section to look for the heading that ends it. Keeps a
# missing marker from skipping into the middle of the body (fail-open instead).
FRONT_MATTER_WORDS = 2000


@dataclass(frozen=True)
class FrontMatter:
    """Where the body starts and why, for the caller's log line."""

    start: int
    reason: str
    dropped_words: int
    total_words: int


def strip_known_boilerplate(text: str) -> str:
    """Remove Standard Ebooks licence text and trailing Uncopyright pages."""
    text = _STANDARD_EBOOKS.sub("", text)
    text = _UNCOPYRIGHT.split(text, maxsplit=1)[0]
    return text.strip()


def _word_count(lines: list[str], skip: set[int],
                first: int = 0, last: int | None = None) -> int:
    last = len(lines) if last is None else last
    return sum(len(lines[i].split()) for i in range(first, last)
               if i not in skip and lines[i].strip())


def _at_boundary(lines: list[str], index: int, furniture: set[int]) -> bool:
    """A heading starts after a blank line or a page break (furniture line)."""
    if index == 0:
        return True
    previous = index - 1
    if previous in furniture:
        return True
    return not lines[previous].strip()


def _body_words(lines: list[str], furniture: set[int], toc: set[int],
                index: int, is_canonical: _Heading) -> int:
    """Words between a canonical heading and the next canonical heading."""
    end = len(lines)
    for j in range(index + 1, len(lines)):
        if j in furniture or j in toc:
            continue
        if lines[j].strip() and is_canonical(lines[j].strip()):
            end = j
            break
    return _word_count(lines, furniture | toc, index + 1, end)


def _toc_entries(lines: list[str], furniture: set[int],
                 is_canonical: _Heading) -> set[int]:
    """Line numbers inside a Contents block, so its headings are not body starts.

    A canonical heading followed by a real body is the end of the block. A TOC entry
    such as "Chapter I .... 3" has no body before the next entry, so it is skipped.
    """
    limit = min(len(lines), max(80, len(lines) // 8))
    heading = next((i for i in range(limit)
                    if i not in furniture and _TOC_HEADING.match(lines[i].strip())), None)
    if heading is None:
        return set()

    entries = {heading}
    for i in range(heading + 1, len(lines)):
        line = lines[i].strip()
        if not line or i in furniture:
            continue
        if is_canonical(line):
            if _body_words(lines, furniture, entries, i, is_canonical) >= MIN_BODY_WORDS:
                break
            entries.add(i)
            continue
        if _is_ordinal_heading(line):
            # A bare "I" / "II" line is a chapter heading, not a table-of-contents
            # entry (those carry a title or a page number).
            break
        words = len(line.split())
        entry_like = (
            (words <= 14 and len(line) <= 100
             and (not _SENTENCE_END.search(line) or _DOT_LEADER.search(line)))
            or bool(_NUMERIC.fullmatch(line))
        )
        if not entry_like:
            break
        entries.add(i)
        if len(entries) > 400:
            break
    return entries


def _paragraphs(lines: list[str], skip: set[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start: int | None = None
    for i, line in enumerate(lines):
        if i in skip or not line.strip():
            if start is not None:
                out.append((start, i))
                start = None
            continue
        if start is None:
            start = i
    if start is not None:
        out.append((start, len(lines)))
    return out


_ORDINAL = re.compile(r"^\s{0,3}[\[('\u2018]?\s*[IVXLCDM]{1,7}\s*[\])'\u2019.:]?\s*$")


def _is_ordinal_heading(line: str) -> bool:
    return bool(_ORDINAL.match(line)) and bool(
        re.match(r"^M{0,4}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$",
                 _ORDINAL.match(line).group(0).strip(" []()'.\u2018\u2019:")))


def _is_front_label(line: str) -> bool:
    return (bool(_FRONT_MATTER.match(line)) and len(line.split()) <= 6
            and not _SENTENCE_END.search(line))


def _previous_content_line(lines: list[str], index: int,
                           furniture: set[int]) -> int | None:
    """The nearest non-blank, non-furniture line before ``index``."""
    i = index - 1
    while i >= 0:
        if i not in furniture and lines[i].strip():
            return i
        i -= 1
    return None


def _section_end(lines: list[str], start: int, skip: set[int],
                 is_heading: _Heading) -> int | None:
    """The first non-front heading after a front-matter section, if nearby.

    ``PREFACE`` followed by prose and then ``FIRST NIGHT`` needs the heading to know
    where the preface ends. Without one within the budget, keeping the text is safer
    than guessing that the next paragraph is the body.
    """
    budget = FRONT_MATTER_WORDS
    for i in range(start, len(lines)):
        line = lines[i].strip()
        if not line or i in skip:
            continue
        budget -= len(line.split())
        if budget < 0:
            return None
        if (is_heading(line) and not _is_front_label(line)
                and _at_boundary(lines, i, skip)):
            return i
    return None


def _safe(start: int, reason: str, lines: list[str],
          furniture: set[int], total: int) -> FrontMatter:
    """Apply the fail-open guards: never lose most of the book to a bad guess."""
    if start <= 0:
        return FrontMatter(0, reason if start == 0 else "unchanged", 0, total)
    dropped = _word_count(lines, furniture, 0, start)
    remaining = total - dropped
    if dropped > total * MAX_DROP_FRACTION or remaining < MIN_REMAINING_WORDS:
        return FrontMatter(0, f"kept front matter (unsafe {reason})", 0, total)
    return FrontMatter(start, reason, dropped, total)


def front_matter_end(lines: list[str], *, is_heading: _Heading,
                     is_canonical: _Heading) -> FrontMatter:
    """Return the first body line, or line 0 when no confident boundary exists."""
    furniture = page_furniture_lines(lines)
    toc = _toc_entries(lines, furniture, is_canonical)
    total = _word_count(lines, furniture)
    if not total:
        return FrontMatter(0, "no text", 0, 0)

    # 1. The first canonical chapter/prologue with a real body after it. TOC entries
    # and page-numbered headings are skipped: they are not the book's start.
    for i, line in enumerate(lines):
        if i in furniture or i in toc:
            continue
        stripped = line.strip()
        if not stripped or not is_canonical(stripped):
            continue
        if not _at_boundary(lines, i, furniture) or _DOT_LEADER.search(stripped):
            continue
        if _body_words(lines, furniture, toc, i, is_canonical) < MIN_BODY_WORDS:
            continue
        return _safe(i, "canonical heading", lines, furniture, total)

    # 2. No chapter headings: the first sustained prose paragraph. Keep the heading
    # immediately above it ("FIRST NIGHT"), but not a title-page line or front label.
    for first, last in _paragraphs(lines, furniture | toc):
        if _word_count(lines, furniture | toc, first, last) < MIN_PROSE_WORDS:
            # A short opening paragraph right after "I" / "II" is still the body:
            # the ordinal is a chapter marker, not part of the title page.
            previous = _previous_content_line(lines, first, furniture)
            if previous is not None and _is_ordinal_heading(lines[previous].strip()):
                return _safe(previous, "ordinal heading before prose",
                             lines, furniture, total)
            continue
        if _is_front_label(lines[first].strip()):
            continue
        start = first
        previous = _previous_content_line(lines, first, furniture)
        if previous is not None and _is_front_label(lines[previous].strip()):
            marker = _section_end(lines, first, furniture | toc, is_heading)
            if marker is not None:
                return _safe(marker, "section after front matter",
                             lines, furniture, total)
            # No marker: keep this paragraph instead of guessing that the next one
            # is the body. A book with no headings at all cannot prove otherwise.
        if (previous is not None and is_heading(lines[previous].strip())
                and not _is_front_label(lines[previous].strip())):
            # A title page is a block of heading-like lines ("THE BOOK" / "JANE DOE").
            # Keep a section heading such as "FIRST NIGHT" only when the line above it
            # is not another heading; otherwise the author name becomes a chapter.
            before = _previous_content_line(lines, previous, furniture)
            if (before is None or not is_heading(lines[before].strip())
                    or _is_ordinal_heading(lines[previous].strip())):
                # A standalone Roman numeral is a chapter marker, not part of the
                # title-page block above it ("THE AWAKENING" / "I" / prose).
                start = previous
        return _safe(start, "first prose", lines, furniture, total)

    return FrontMatter(0, "no body start found", 0, total)
