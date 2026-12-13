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
from collections import Counter
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .headings import HEADING_WORDS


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
    r"this\s+(?:edition|book)\s+(?:is|was)\s+published"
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


# Any heading word the splitter accepts is protected from running-head removal.
# "Letter 1" and "Stave One" are real headings, not repeated page furniture.
_CHAPTER_MARK = re.compile(rf"^(?:{HEADING_WORDS})\b", re.IGNORECASE)


def _learn_varying_heads(lines: list[str], min_repeats: int = 3) -> set[str]:
    """Running heads whose page number varies, matched on the digit-normalised form.

    A key must carry a number (a page marker) to qualify: an all-caps line without
    one is as likely to be a refrain or dialogue. Chapter markers ("CHAPTER 3",
    "Part 2") are never heads, even when they repeat with different numbers.
    """
    counts: dict[str, int] = {}
    for line in lines:
        text = line.strip()
        if _is_head_shape(text):
            counts[_head_key(text)] = counts.get(_head_key(text), 0) + 1
    return {
        key for key, count in counts.items()
        if count >= min_repeats and "#" in key
        and not _CHAPTER_MARK.match(key)
    }


def _furniture_rule(line: str) -> str | None:
    if _BRACKET_NUMBER.match(line):
        return "page-number"
    if _PAGE_WORD.match(line):
        return "page-number"
    if _BARE_NUMBER.match(line) and not _YEAR.match(line.strip("-. ")):
        return "page-number"
    if len(line) <= _FURNITURE_MAX and len(line.split()) <= 12:
        if _ARCHIVE.search(line):
            return "archive-stamp"
        if _IMPRINT.match(line):
            return "imprint"
        # A bare house name is an imprint; "Macmillan was late that day." is prose.
        if (len(line) <= 40 and not line.endswith((".", "!", "?"))
                and _IMPRINT_NAME.match(line)):
            return "imprint"
    return None


def _line_furniture_rule(line: str, heads: set[str]) -> str | None:
    rule = _furniture_rule(line)
    if rule is None and _is_head_shape(line) and _head_key(line) in heads:
        rule = "running-head"
    return rule


def page_furniture_lines(lines: list[str]) -> set[int]:
    """Line numbers that are page furniture, never body or chapter headings.

    The caller can skip these while looking for headings without changing the text,
    so the per-chapter cleanup still records and removes them later.
    """
    heads = _learn_varying_heads(lines)
    return {
        i for i, line in enumerate(lines)
        if line.strip() and _line_furniture_rule(line.strip(), heads)
    }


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
        rule = _line_furniture_rule(stripped, heads)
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
        if self._path is None:
            self.prune()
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


# ---------------------------------------------------------------- spelling

_TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
# A verifier may only return one word, never a phrase or markup.
_WORD_REPLY = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")
# Languages pyspellchecker 0.9 ships a dictionary for. Anything else is skipped:
# checking Hindi or Polish against English would "correct" real words.
_SPELLING_LANGUAGES = frozenset(
    {"ar", "eu", "de", "en", "es", "fa", "fr", "it", "lv", "nl", "pt", "ru"})
_MAX_SUSPECTS = 80


def _bounded_distance(a: str, b: str, limit: int = 1) -> int:
    """Optimal-string-alignment distance (a transposition counts as one edit).

    Abandoned as soon as every cell of a row exceeds ``limit``, so it stays cheap.
    """
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before_previous: list[int] | None = None
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, 1):
        current = [i]
        for j, char_b in enumerate(b, 1):
            value = min(previous[j] + 1, current[j - 1] + 1,
                        previous[j - 1] + (char_a != char_b))
            if (before_previous is not None and i > 1 and j > 1
                    and char_a == b[j - 2] and a[i - 2] == char_b):
                value = min(value, before_previous[j - 2] + 1)
            current.append(value)
        if min(current) > limit:
            return limit + 1
        before_previous, previous = previous, current
    return previous[-1]


@lru_cache(maxsize=8)
def _dictionary_for(code: str):
    """One loaded dictionary per language: parsing its word list is not cheap."""
    try:
        from spellchecker import SpellChecker
    except ImportError:
        return None
    return SpellChecker(distance=1, language=code)


def _default_dictionary(language: str | None = None):
    """The book's own dictionary, or ``None`` when that language has none.

    Defaulting to English for every book would flag French or Spanish words as
    misspelled; a language without a dictionary is left untouched instead.
    """
    code = (language or "en").strip().lower().replace("_", "-").split("-", 1)[0]
    if code not in _SPELLING_LANGUAGES:
        return None
    return _dictionary_for(code)


def _context(text: str, token: str, width: int = 60) -> str:
    match = re.search(rf"\b{re.escape(token)}\b", text)
    if not match:
        return ""
    return text[max(0, match.start() - width):match.end() + width].replace("\n", " ")


def _dictionary_suspects(text: str, dictionary) -> list[tuple[str, str]]:
    tokens = _TOKEN.findall(text)
    counts = Counter(token.lower() for token in tokens)
    capitalised = {token.lower() for token in tokens if token[:1].isupper()}
    suspects: list[tuple[str, str]] = []
    for token, count in counts.items():
        # Rare, fully lowercase and never capitalised in this text: names and
        # sentence starts stay untouched, and a recurring token is trusted.
        if len(token) < 4 or count > 2 or token in capitalised or not token.islower():
            continue
        if dictionary.known([token]):
            continue
        proposal = dictionary.correction(token)
        if (proposal and proposal != token and proposal.isalpha()
                and _bounded_distance(token, proposal) <= 1):
            suspects.append((token, proposal))
    return suspects[:_MAX_SUSPECTS]


def correct_spellings(text: str, *, dictionary=None, verifier=None,
                      language: str | None = None) -> CleanedText:
    """Fix rare lowercase OCR misspellings; an optional verifier reviews proposals.

    The dictionary does the work: only unknown tokens that occur at most twice, are
    fully lowercase and are never capitalised elsewhere are proposed, and only a
    one-edit-distance replacement is accepted. ``verifier`` (the LLM, when routed)
    then sees just that short list - never the chapter - and may veto or replace a
    proposal. If the verifier fails, the dictionary's proposals are kept.
    """
    if dictionary is None:
        dictionary = _default_dictionary(language)
    if dictionary is None:
        return CleanedText(text)
    suspects = _dictionary_suspects(text, dictionary)
    if not suspects:
        return CleanedText(text)

    proposals = dict(suspects)
    if verifier is not None:
        try:
            verdicts = verifier([(token, proposal, _context(text, token))
                                 for token, proposal in suspects])
        except Exception:
            verdicts = {}
        for token, verdict in (verdicts or {}).items():
            if token not in proposals:
                continue
            if verdict is None:
                proposals.pop(token)
            elif (isinstance(verdict, str) and _WORD_REPLY.fullmatch(verdict)
                  and verdict != token):
                proposals[token] = verdict

    notes: list[HygieneNote] = []
    out = text
    for token, replacement in proposals.items():
        out, count = re.subn(rf"\b{re.escape(token)}\b", replacement, out)
        if count:
            notes.append(HygieneNote("spelling", token, replacement))
    return CleanedText(out, tuple(notes))
