"""Chapter text hygiene before cast extraction and attribution.

OCR and PDF extraction leave page furniture in the text: bare page numbers,
running heads, publisher imprints and archive stamps. They cost LLM context and
occasionally get read aloud, but they are not the book, so they are removed.
Content lines are never rewritten: a line is either kept verbatim or dropped as
furniture, and every change is written to a per-revision JSONL log that is
deleted after ``AAB_TEXT_CLEANUP_LOG_DAYS`` (default 7).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class HygieneNote:
    """One change, kept for the operator's diff log."""

    rule: str
    original: str
    replacement: str = ""


@dataclass(frozen=True)
class CleanedText:
    text: str
    notes: tuple[HygieneNote, ...] = ()


# A line that is only a number (with optional brackets/dashes) is a page marker.
_BRACKET_NUMBER = re.compile(r"^[\[(]\s*\d{1,4}\s*[\])]$")
_BARE_NUMBER = re.compile(r"^[-–—.\s]*\d{1,4}[-–—.\s]*$")
_PAGE_WORD = re.compile(r"^(?:page|p\.)\s*\d{1,4}$", re.IGNORECASE)
_YEAR = re.compile(r"^1\d{3}$|^20\d{2}$")

_IMPRINT = re.compile(
    r"^(?:"
    r"printed\s+(?:in|by)|published\s+(?:by|in)|"
    r"copyright\b|©|all\s+rights\s+reserved|isbn\b|"
    r"first\s+(?:published|edition)|library\s+of\s+congress|"
    r"manufactured\s+in|distributed\s+by|"
    r"this\s+(?:edition|book)\s+(?:is|was)\s+published|"
    r"a\s+\w[\w\s&'-]{0,40}\s+(?:book|edition)"
    r")",
    re.IGNORECASE,
)
_IMPRINT_NAME = re.compile(
    r"^(?:penguin|vintage|bantam|oxford\s+university\s+press|macmillan|harpercollins|"
    r"harper\s+collins|faber\s*(?:&|and)\s*faber|secker\s*(?:&|and)\s*warburg|"
    r"jonathan\s+cape|picador|pan\s+books|signet|mentor|de\s+simone)\b",
    re.IGNORECASE,
)
_ARCHIVE = re.compile(
    r"(?:archive\.org|openlibrary|digitized\s+by|inlibrary|universal\s+library|"
    r"scanning\s+center|internet\s+archive)",
    re.IGNORECASE,
)

# Longest line still treated as furniture; real prose is longer.
_FURNITURE_MAX = 100
_HEAD_MAX_CHARS = 60
_HEAD_MAX_WORDS = 8


def _is_head_shape(line: str) -> bool:
    """Short, no sentence punctuation: the shape of a running head, not prose."""
    if len(line) > _HEAD_MAX_CHARS or len(line.split()) > _HEAD_MAX_WORDS:
        return False
    if not any(ch.isalpha() for ch in line):
        return False
    return not line.rstrip().endswith((".", "!", "?", ",", ";", ":", "”", "’"))


def _head_key(line: str) -> str:
    key = re.sub(r"\d+", "#", line.strip().lower())
    return re.sub(r"\s+", " ", key)


def _learn_varying_heads(lines: list[str], min_repeats: int = 3) -> set[str]:
    """Running heads whose page number varies, matched on the digit-normalised form.

    Only head-shaped lines count, and the key must either carry a number (a page
    marker) or be a multi-word all-caps line, so ordinary short dialogue cannot
    be mistaken for a header.
    """
    counts: dict[str, int] = {}
    for line in lines:
        text = line.strip()
        if _is_head_shape(text):
            counts[_head_key(text)] = counts.get(_head_key(text), 0) + 1
    return {
        key for key, count in counts.items()
        if count >= min_repeats
        and ("#" in key or (key.isupper() and len(key.split()) >= 2))
    }


def _furniture_rule(line: str) -> str | None:
    if _BRACKET_NUMBER.match(line):
        return "page-number"
    if _PAGE_WORD.match(line):
        return "page-number"
    if _BARE_NUMBER.match(line) and not _YEAR.match(line.strip("-. ")):
        return "page-number"
    if len(line) <= _FURNITURE_MAX:
        if _ARCHIVE.search(line):
            return "archive-stamp"
        if _IMPRINT.match(line) or _IMPRINT_NAME.match(line):
            return "imprint"
    return None


def clean_chapter_text(text: str) -> CleanedText:
    """Drop page furniture and rejoin words broken across lines.

    Kept lines are byte-for-byte identical; only furniture lines are removed.
    """
    notes: list[HygieneNote] = []

    joined = re.sub(r"\u00ac\s*", "", text)
    if joined != text:
        notes.append(HygieneNote("dehyphenate", text, joined))
    text = joined
    joined = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[a-z])", "", text)
    if joined != text:
        notes.append(HygieneNote("dehyphenate", text, joined))
    text = joined

    lines = text.split("\n")
    heads = _learn_varying_heads(lines)
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            kept.append(line)
            continue
        rule = _furniture_rule(stripped)
        if rule is None and _is_head_shape(stripped) and _head_key(stripped) in heads:
            rule = "running-head"
        if rule:
            notes.append(HygieneNote(rule, stripped))
            continue
        kept.append(line)
    return CleanedText("\n".join(kept), tuple(notes))


@dataclass
class DiffLog:
    """Append-only JSONL of hygiene changes for one revision, pruned after a week."""

    directory: Path
    revision_id: str
    keep_days: int = 7
    _path: Path | None = field(default=None, init=False)

    def record(self, where: str, notes: tuple[HygieneNote, ...]) -> None:
        if not notes:
            return
        self.prune()
        if self._path is None:
            self.directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            self._path = self.directory / f"{stamp}-{self.revision_id}.jsonl"
        with self._path.open("a", encoding="utf-8") as handle:
            for note in notes:
                handle.write(json.dumps({
                    "revision_id": self.revision_id, "where": where,
                    "rule": note.rule, "original": note.original,
                    "replacement": note.replacement,
                }, ensure_ascii=False) + "\n")

    def prune(self) -> int:
        """Delete logs older than ``keep_days``; returns how many were removed."""
        if not self.directory.exists():
            return 0
        cutoff = time.time() - self.keep_days * 86400
        removed = 0
        for path in self.directory.glob("*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed
