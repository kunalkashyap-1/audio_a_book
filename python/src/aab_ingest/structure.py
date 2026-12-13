"""Text-only structure helpers for the LLM-assisted chapter planner.

Nothing here calls a model. The functions find a bounded front-matter packet, build a
permissive body skeleton, and align a printed outline to that skeleton. The model's
only job is to read the outline; the alignment stays deterministic and auditable.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass
from typing import Sequence

# Contents headings in the languages the app already supports. OCR noise around the
# word is tolerated; the line itself does not have to be clean.
_CONTENTS = re.compile(
    r"^[\W\d_]{0,6}(?:contents|table\s+of\s+contents|inhalt|inhaltsverzeichnis|"
    r"contenido|[ií]ndice|sommaire|inhoud|contenuto|sum[aá]rio|[oо]главление|"
    r"содержание|目次|目录|فهرس|المحتويات|สารบัญ|daftar\s+isi)\b",
    re.IGNORECASE)
_NUMERAL = re.compile(r"^[\s\dIVXLCDMivxlcdm.()\-–—]+$")
_SENTENCE_END = re.compile(r"[.!?][\"'”’)]?$")

# Scan far enough into the book that a long dedication, acknowledgements or thank-you
# note cannot hide the Contents. The window after it covers long TOC pages.
_FRONT_SCAN_FRACTION = 0.35
_FRONT_SCAN_MIN_LINES = 800
_FRONT_WINDOW_AFTER = 320
_FRONT_TITLE_LINES = 60
_FRONT_MAX_CHARS = 16000

_SKELETON_MAX_CHARS = 18000
_SKELETON_MAX_ROWS = 900
_MAX_HEADING_WORDS = 14
_MAX_HEADING_CHARS = 120


@dataclass(frozen=True)
class SkeletonLine:
    """One compact body row the outline can be aligned against."""

    line: int
    text: str
    kind: str          # heading | numeral | opening
    words: int


@dataclass(frozen=True)
class OutlineEntry:
    title: str
    level: int = 1
    page: int | None = None


@dataclass(frozen=True)
class OutlineMatch:
    entry: OutlineEntry
    row: int           # index into the skeleton
    line: int
    text: str
    score: float


def normalize(value: str) -> str:
    """Casefold, strip accents and punctuation, keep any script's letters and digits."""
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = (text.replace("’", "'").replace("‘", "'")
            .replace("“", '"').replace("”", '"').casefold())
    return " ".join("".join(char if char.isalnum() else " " for char in text).split())


def similarity(left: str, right: str) -> float:
    """OCR-tolerant title similarity in [0, 1]."""
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ca, cb = a.replace(" ", ""), b.replace(" ", "")
    if ca == cb:
        return 1.0
    if min(len(ca), len(cb)) >= 4 and (ca in cb or cb in ca):
        return 0.95
    ratio = difflib.SequenceMatcher(None, ca, cb).ratio()
    words_a, words_b = set(a.split()), set(b.split())
    overlap = len(words_a & words_b) / max(1, min(len(words_a), len(words_b)))
    return max(ratio, 0.9 * overlap)


def contents_lines(lines: Sequence[str]) -> list[int]:
    return [index for index, line in enumerate(lines) if _CONTENTS.match(line.strip())]


def front_matter_packet(text: str) -> str:
    """A bounded packet with the title page and every Contents window.

    The scan bound is a fraction of the book, not a fixed 150 lines, so a long
    dedication or acknowledgements section before the Contents does not hide it.
    """
    lines = text.splitlines()
    if not lines:
        return ""
    limit = min(len(lines), max(_FRONT_SCAN_MIN_LINES,
                               int(len(lines) * _FRONT_SCAN_FRACTION)))
    found = [index for index in contents_lines(lines[:limit])]
    if not found:
        return "\n".join(lines[:_FRONT_TITLE_LINES * 6])[:_FRONT_MAX_CHARS]
    blocks: list[str] = ["\n".join(lines[:_FRONT_TITLE_LINES])]
    for index in found[:2]:
        start = max(0, index - 20)
        end = min(len(lines), index + _FRONT_WINDOW_AFTER)
        blocks.append("\n".join(lines[start:end]))
    return "\n\n".join(blocks)[:_FRONT_MAX_CHARS]


def _heading_like(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > _MAX_HEADING_CHARS:
        return False
    if len(stripped.split()) > _MAX_HEADING_WORDS:
        return False
    return not _SENTENCE_END.search(stripped) or stripped.isupper()


def _heading_block(block: Sequence[str]) -> bool:
    """A short block that reads as a printed heading, not wrapped prose."""
    words = sum(len(line.split()) for line in block)
    if len(block) > 6 or words > 40 or words / max(1, len(block)) > 9:
        return False
    if not all(_heading_like(line) or _NUMERAL.fullmatch(line) for line in block):
        return False
    letters = sum(char.isalpha() for line in block for char in line)
    uppercase = sum(char.isupper() for line in block for char in line)
    content = [word for line in block for word in line.split()
               if any(char.isalpha() for char in word)]
    if not content:
        return True  # a page number or other pure numeral block
    capitalised = sum(1 for word in content if word[:1].isupper())
    return (uppercase >= 0.6 * max(1, letters)
            or capitalised >= 0.5 * max(1, len(content)))


def _body_rows(text: str) -> tuple[list[SkeletonLine], list[int]]:
    """Every plausible heading, plus one compressed row per prose paragraph.

    Work is done per blank-line-delimited block: a short block whose lines all look
    like headings is a heading block (multi-line titles included); anything else is
    prose, where only the first line is kept as context. This keeps wrapped prose
    lines from masquerading as headings while never requiring a heading vocabulary.
    """
    lines = text.splitlines()
    rows: list[SkeletonLine] = []
    paragraph_starts: list[int] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        end = index
        while end < len(lines) and lines[end].strip():
            end += 1
        block = [lines[offset].strip() for offset in range(index, end)]
        if _heading_block(block):
            for offset, line in enumerate(block):
                numeral = bool(_NUMERAL.fullmatch(line)) and any(
                    char.isalnum() for char in line)
                rows.append(SkeletonLine(
                    index + offset, line[:200],
                    "numeral" if numeral else "heading", len(line.split())))
        else:
            paragraph_starts.append(index)
            first = block[0]
            first_words = len(first.split())
            opening = " ".join(first.split()[:_MAX_HEADING_WORDS])
            if first_words > _MAX_HEADING_WORDS:
                opening += " …"
            rows.append(SkeletonLine(index, opening, "opening", first_words))
            for offset, line in enumerate(block[1:], 1):
                if _NUMERAL.fullmatch(line) and any(char.isalnum() for char in line):
                    rows.append(SkeletonLine(
                        index + offset, line[:200], "numeral", len(line.split())))
        index = end
    return rows, paragraph_starts


def _followed_by_prose(rows: Sequence[SkeletonLine], index: int) -> bool:
    """A real body heading has prose within the next few rows; a TOC entry does not."""
    for row in rows[index + 1:index + 4]:
        if row.kind == "numeral":
            # A heading immediately followed by a page number is a Contents entry.
            return False
        if row.kind == "opening":
            return True
    return False


def build_skeleton(text: str, *, contents_after: int | None = None) -> list[SkeletonLine]:
    """A permissive, bounded body skeleton.

    ``contents_after`` is the line of a Contents heading: rows before it and the TOC
    tail right after it are dropped, and alignment starts at the first heading that is
    actually followed by prose.
    """
    rows, _ = _body_rows(text)
    if contents_after is not None:
        rows = [row for row in rows if row.line > contents_after]

    start = 0
    for index in range(len(rows)):
        if rows[index].kind in {"heading", "numeral"} and _followed_by_prose(rows, index):
            start = index
            break
    rows = rows[start:]

    # Keep headings first, then numerals, then prose openings. Headings are what the
    # outline aligns against; openings are context and are the first to be dropped.
    def priority(row: SkeletonLine) -> tuple[int, int]:
        if row.kind == "heading":
            return 0, row.line
        if row.kind == "numeral":
            return 1, row.line
        return 2, row.line

    kept: list[SkeletonLine] = []
    used = 0
    for row in sorted(rows, key=priority):
        cost = len(row.text) + 16
        if used + cost > _SKELETON_MAX_CHARS or len(kept) >= _SKELETON_MAX_ROWS:
            continue
        kept.append(row)
        used += cost
    return sorted(kept, key=lambda row: row.line)


def align_outline(outline: Sequence[OutlineEntry], skeleton: Sequence[SkeletonLine],
                  *, threshold: float = 0.70) -> list[OutlineMatch]:
    """Order-preserving best alignment of outline entries to skeleton rows.

    Dynamic programming maximizes the summed similarity, so a noisy early line cannot
    steal the match that belongs to a later, clearer heading.
    """
    entries = [entry for entry in outline if entry.title.strip()]
    n, m = len(entries), len(skeleton)
    if not n or not m:
        return []
    scores = [[0.0] * (m + 1) for _ in range(n + 1)]
    choice = [[0] * (m + 1) for _ in range(n + 1)]  # 1 skip entry, 2 skip row, 3 match
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best, step = scores[i - 1][j], 1
            if scores[i][j - 1] > best:
                best, step = scores[i][j - 1], 2
            sim = similarity(entries[i - 1].title, skeleton[j - 1].text)
            if sim >= threshold:
                value = scores[i - 1][j - 1] + sim + 0.5
                if value >= best:
                    best, step = value, 3
            scores[i][j], choice[i][j] = best, step

    matches: list[OutlineMatch] = []
    i, j = n, m
    while i > 0 and j > 0:
        step = choice[i][j]
        if step == 3:
            row = skeleton[j - 1]
            matches.append(OutlineMatch(
                entry=entries[i - 1], row=j - 1, line=row.line, text=row.text,
                score=similarity(entries[i - 1].title, row.text)))
            i -= 1
            j -= 1
        elif step == 1:
            i -= 1
        else:
            j -= 1
    return list(reversed(matches))


def choose_title(outline_title: str, line_text: str) -> str:
    """Prefer the fuller printed form when one title contains the other."""
    a, b = normalize(outline_title), normalize(line_text)
    if not b:
        return outline_title
    if a == b:
        return outline_title
    if a in b:
        return line_text.strip()
    if b in a:
        return outline_title
    return outline_title


def needs_structure_review(chapters: Sequence, text: str) -> bool:
    """Cheap gate: only suspicious splits pay for the planning call."""
    if not chapters:
        return True
    total = sum(len(chapter.text.split()) for chapter in chapters)
    if total < 2000:
        return False
    largest = max(len(chapter.text.split()) for chapter in chapters)
    if len(chapters) >= 3 and largest > max(3000, int(total * 0.25)):
        return True
    if len(chapters) == 2 and largest > total * 0.6:
        return True
    if len(chapters) < 3 and total > 20000:
        return True
    if any(chapter.confidence <= 0.3 for chapter in chapters):
        return True
    titles = [normalize(chapter.title) for chapter in chapters]
    if len(set(titles)) < len(titles) * 0.8:
        return True
    if any(_NUMERAL.fullmatch(chapter.title.strip()) for chapter in chapters):
        return True
    contents = contents_lines(text.splitlines())
    if contents and len(chapters) < 3:
        return True
    return False
