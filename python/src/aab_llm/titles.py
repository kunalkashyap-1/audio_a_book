"""LLM cleanup of chapter names, on the existing ``chapters`` route.

The deterministic splitter already finds chapter boundaries; what it cannot do is
finish a title that the book printed across several lines ("The Psychology Of" /
"ASSERTIVENESS") or repair OCR in a heading. One compact call per book does that,
with the parser's own heading material as the only allowed source of title words so
the model can never invent a title from the plot.

The pass is cosmetic: any failure returns no names and the parser's titles stay.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from typing import Any, Sequence

from aab_core import Paused
from aab_ingest import Chapter
from aab_llm.client import ChatClient

log = logging.getLogger("aab.llm.titles")

TITLES_PROMPT = """You are cleaning the printed chapter headings of an audiobook.
Each item has: index, heading (the parser's heading), pov_label and part (labels the
parser moved out of the body), and subtitle (the printed lines directly under the
heading, joined with " / ").

Return each chapter's printed name, WITHOUT the chapter number/label.
- Only heading, pov_label and subtitle may supply title words. Never invent or
  summarize a title from the plot.
- The heading may be only part of the title. If subtitle continues it, or pov_label
  holds the first half, return the complete printed title by joining them in printed
  order.
- If the chapter has only a number and no printed name anywhere, return null.
- Fix OCR errors (OP->of, WHIC1I->which, Xv11->XVII), line breaks, case, punctuation
  and apostrophes.
- Keep the book's language. Do not translate.
- Return ALL items in order as JSON:
{"chapters": [{"index": 0, "name": "..."}, {"index": 1, "name": null}]}
Return no commentary outside JSON.
"""

# One call per 40 chapters keeps the prompt and the answer inside a small routed
# model's context; ordinary books stay a single call.
_ITEMS_PER_CALL = 40
_MAX_NAME_CHARS = 300
_MAX_SUBTITLE_CHARS = 180
_MAX_SUBTITLE_LINES = 3

# A heading that carries only a structural label, so a printed name can be appended.
_GENERIC_HEADING = re.compile(
    r"^(chapter|part|book|act|stave|section|volume|letter|night)\b", re.IGNORECASE)
_TITLE_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]+")
_STOPWORDS = frozenset(
    "the a an and or of to in on for with by from at as is are was were be been it "
    "its this that these those his her their your our my not no".split())
# Printed under a title, these are genre labels rather than part of the name.
_GENERIC_SUFFIXES = frozenset(
    {"a story", "a novel", "a tale", "a play", "an episode", "a romance", "a novella"})


def _ocr_suspect(text: str) -> bool:
    """A mostly-uppercase heading with a lowercase run or digits is OCR-damaged.

    The model is allowed to repair those (TfflRD -> Third, fflSTORY -> Story); the
    word-traceability guard would otherwise reject the repair it asked for.
    """
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return False
    upper = sum(char.isupper() for char in letters) / len(letters)
    return upper >= 0.6 and (any(char.islower() for char in letters)
                            or any(char.isdigit() for char in text))


def _norm(value: str) -> str:
    text = (value or "").replace("’", "'").casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _distance(left: str, right: str) -> int:
    """Small Levenshtein with an early length cut-off (OCR comparison only)."""
    if abs(len(left) - len(right)) > 2:
        return 9
    previous = list(range(len(right) + 1))
    for i, char in enumerate(left, 1):
        current = [i]
        for j, other in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (char != other)))
        previous = current
    return previous[-1]


def _heading_like(line: str) -> bool:
    """A printed heading line, not ordinary prose.

    All-caps headings may end with a period ("OF THE LATTER AFTER HIS DEATH."),
    while a sentence in mixed case may not.
    """
    raw = line.strip()
    if not raw or raw[0] in "_([{“\"'":
        return False
    if len(raw) > 120 or len(raw.split()) > 14:
        return False
    core = raw.rstrip("”\"'")
    if core.endswith((".", "!", ";", ":")) and not raw.isupper():
        return False
    if sum(char.isalpha() for char in raw) < 2:
        return False
    words = [word for word in raw.split() if any(char.isalpha() for char in word)]
    capitalised = sum(1 for word in words if word[:1].isupper())
    return raw.isupper() or capitalised >= max(1, int(0.6 * len(words)))


def _subtitle(text: str) -> str:
    """Printed heading lines at the start of a chapter body, joined for the payload."""
    lines = [line.strip() for line in (text or "").splitlines()]
    out: list[str] = []
    position = 0
    while position < len(lines) and len(out) < _MAX_SUBTITLE_LINES:
        line = lines[position]
        if not line:
            if out:
                break
            position += 1
            continue
        if not _heading_like(line):
            break
        if len(" ".join(out + [line])) > _MAX_SUBTITLE_CHARS:
            break
        out.append(line)
        position += 1
    return " / ".join(out)


def _items(chapters: Sequence[Chapter]) -> list[dict]:
    """Only chapters from real structure; fallback chunks have no printed names."""
    items: list[dict] = []
    for index, chapter in enumerate(chapters):
        if chapter.confidence <= 0.3:
            continue
        subtitle = _subtitle(chapter.text)
        if not (chapter.title or chapter.pov_label or chapter.part or subtitle):
            continue
        items.append({
            "index": index,
            "heading": chapter.title,
            "pov_label": chapter.pov_label or None,
            "part": chapter.part or None,
            "subtitle": subtitle or None,
        })
    return items


def _supplied(item: dict) -> str:
    return " ".join(str(item[key]) for key in
                    ("heading", "pov_label", "part", "subtitle") if item.get(key))


def _traceable(name: str, item: dict) -> bool:
    """Every Latin-script title word must come from the parser's heading material.

    Non-Latin words pass: the guard cannot judge them and a false rejection would be
    worse than keeping the model's answer.
    """
    text = _norm(_supplied(item))
    # Only a damaged *heading* licenses free OCR repair; an all-caps subtitle is not
    # proof that the model may add words the book never printed.
    if _ocr_suspect(str(item.get("heading") or "")):
        return True
    tokens = text.split()
    compact = text.replace(" ", "")
    for word in _TITLE_WORD.findall(name):
        key = _norm(word)
        if not key or key in _STOPWORDS or len(key) < 3:
            continue
        if " " in key:
            if key in text:
                continue
        else:
            if key in tokens:
                continue
            limit = 1 if len(key) <= 4 else 2
            if any(_distance(key, token) <= limit for token in tokens):
                continue
            if key in compact:
                continue
        return False
    return True


def _clean_name(raw: Any, item: dict) -> str | None:
    if not isinstance(raw, str):
        return None
    name = re.sub(r"\s+", " ", raw).strip()[:_MAX_NAME_CHARS]
    if not name or name.casefold() in {"null", "none", "n/a"}:
        return None
    if not any(char.isalpha() for char in name):
        return None
    if not _traceable(name, item):
        log.info("chapter title %r rejected: words not in %r", name, item["heading"])
        return None
    return name


def _parse_names(raw: Any, items: Sequence[dict]) -> dict[int, str]:
    entries = raw
    if isinstance(raw, dict):
        entries = raw.get("chapters", raw.get("titles", []))
    if not isinstance(entries, list):
        return {}
    allowed = {item["index"]: item for item in items}
    names: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        if isinstance(index, str) and index.strip().isdigit():
            index = int(index)
        if not isinstance(index, int) or isinstance(index, bool) or index not in allowed:
            continue
        name = _clean_name(entry.get("name") or entry.get("title"), allowed[index])
        if name:
            names[index] = name
    return names


def clean_chapter_titles(chapters: Sequence[Chapter], client: ChatClient | None,
                         *, language: str | None = None) -> dict[int, str]:
    """Return chapter index -> printed name for one book, or ``{}``.

    ``client`` is the existing ``chapters`` route client. The call is optional: no
    client, no reliable chapters, a provider error or invalid JSON all yield no names.
    """
    if client is None or not getattr(client, "available", True):
        return {}
    items = _items(chapters)
    if not items:
        return {}
    names: dict[int, str] = {}
    for start in range(0, len(items), _ITEMS_PER_CALL):
        chunk = items[start:start + _ITEMS_PER_CALL]
        payload = {"chapters": chunk, "language": language or "en"}
        try:
            raw = client.chat_json(
                [{"role": "user",
                  "content": TITLES_PROMPT + "\n---\n"
                  + json.dumps(payload, ensure_ascii=False)}],
                retries=1,
                timeout=60,
                options={"temperature": 0, "max_tokens": 4000},
            )
        except Paused:
            raise
        except Exception as exc:
            log.info("chapter title pass failed (%s); keeping parser titles", exc)
            continue
        names.update(_parse_names(raw, chunk))
    return names


def _join_title(heading: str, name: str) -> str:
    """Combine the parser's heading with the printed name, without losing labels."""
    head, printed = _norm(heading), _norm(name)
    if not printed:
        return heading
    if printed == head:
        return name
    if printed in head:
        return heading
    if printed.startswith(head):
        suffix = printed[len(head):].strip()
        if suffix in _GENERIC_SUFFIXES:
            return heading
        return name
    if head.startswith(printed):
        return heading
    if _GENERIC_HEADING.match((heading or "").strip()):
        label = re.sub(r"^([A-Za-z]+)", lambda match: match.group(1).capitalize(), heading)
        return f"{label.rstrip('.: ')}: {name}"
    return heading


def apply_chapter_titles(chapters: Sequence[Chapter],
                         names: dict[int, str]) -> list[Chapter]:
    """Return chapters with each validated name joined to its heading."""
    if not names:
        return list(chapters)
    out: list[Chapter] = []
    for index, chapter in enumerate(chapters):
        name = names.get(index)
        title = _join_title(chapter.title, name) if name else chapter.title
        out.append(chapter if title == chapter.title else replace(chapter, title=title))
    return out
