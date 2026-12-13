"""LLM-assisted book structure: read the printed outline, then align it to the text.

The model only interprets the front matter. Boundary assignment is the deterministic
alignment in :mod:`aab_ingest.structure`, so a bad answer can rename chapters but can
never scramble the text or invent positions.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Sequence

from aab_core import Paused
from aab_ingest import Chapter, display_title
from aab_ingest.structure import (OutlineEntry, OutlineMatch, align_outline,
                                  build_skeleton, choose_title,
                                  contents_lines, front_matter_packet,
                                  normalize, similarity)
from aab_llm.client import ChatClient

log = logging.getLogger("aab.llm.structure")

OUTLINE_PROMPT = """You are reading the front matter of a book, possibly OCR'd.
Extract the printed outline (the Contents/table of contents) as a hierarchy.

Return ONLY a JSON object with this shape:
{"outline": [{"title": "White Nights", "level": 1, "page": 1},
             {"title": "Part I: Underground", "level": 2, "page": 57}]}

Rules:
- Use only the supplied text. Never add titles from your own knowledge of the book.
- The Contents page is authoritative: include every Contents entry, even the first
  work when its name is the same as the collection's title.
- Level 1 for a work or top-level chapter, 2 for its parts, 3 for named sections.
- Include works, parts, chapters and named sections the Contents lists.
- Exclude the cover/title page, author, publisher, copyright, dedication, preface,
  acknowledgements, advertisements and thank-you pages.
- Repair OCR in titles, but keep the printed wording. Keep the book's language.
- Omit "page" when no page number is printed.
- If there is no Contents page, return {"outline": []}.
Return no commentary outside JSON.
"""

_MAX_OUTLINE = 200
_MIN_OUTLINE_MATCH = 0.55
_MIN_CHAPTER_WORDS = 60
_MAX_REFINED_SPANS = 3
_REFINE_MIN_WORDS = 12000

SUBHEADINGS_PROMPT = """You are looking at the skeleton of one work inside a collection.
List only the printed named section headings that divide this work (for example
"FIRST NIGHT", "NASTENKA'S STORY", "THIRD NIGHT"), using the line numbers shown.

Return ONLY JSON:
{"subheadings": [{"line": 120, "title": "First Night"}]}

Rules:
- Ignore the work's own subtitle at the top, bare numbers (VII, 2), page numbers,
  running heads and ordinary prose.
- Only pick a line that is supplied. Never invent a line number.
- Clean OCR in the title (TfflRD -> Third), keep the printed wording and language.
  Use the sequence of nearby headings: a damaged ordinal between SECOND NIGHT and
  FOURTH NIGHT is THIRD NIGHT, and NASTENKA'S fflSTORY is Nastenka's Story.
- Return {"subheadings": []} when the work has no named sections.
Return no commentary outside JSON.
"""
_GENERIC_TITLE = re.compile(
    r"^(?:chapter|part|book|act|stave|section|volume|letter|night)\s*[.:]?\s*"
    r"(?:[ivxlcdm]+|\d+)?\s*$", re.IGNORECASE)


def _outline_entries(raw: object) -> list[OutlineEntry]:
    entries = raw.get("outline", raw.get("chapters", [])) if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return []
    out: list[OutlineEntry] = []
    seen: set[str] = set()
    for entry in entries[:_MAX_OUTLINE]:
        if not isinstance(entry, dict):
            continue
        title = re.sub(r"\s+", " ", str(entry.get("title") or entry.get("name") or "")).strip()
        if not title or len(title) > 300:
            continue
        key = normalize(title)
        if not key or key in seen:
            continue
        seen.add(key)
        try:
            level = int(entry.get("level") or 1)
        except (TypeError, ValueError):
            level = 1
        page = entry.get("page")
        if not isinstance(page, int) or isinstance(page, bool) or page <= 0:
            page = None
        out.append(OutlineEntry(title=title, level=max(1, min(6, level)), page=page))
    return out


def _traceable(title: str, packet: str) -> bool:
    """The outline must be grounded in the front matter, not the model's memory."""
    lines = [line for line in packet.splitlines() if line.strip()]
    if not lines:
        return False
    best = max(similarity(title, line) for line in lines)
    return best >= _MIN_OUTLINE_MATCH


def request_outline(packet: str, client: ChatClient, language: str = "en"
                    ) -> list[OutlineEntry]:
    try:
        raw = client.chat_json(
            [{"role": "user",
              "content": OUTLINE_PROMPT + "\n---\n"
              + json.dumps({"language": language, "front_matter": packet},
                           ensure_ascii=False)}],
            retries=1,
            timeout=60,
            options={"temperature": 0, "max_tokens": 3000},
        )
    except Paused:
        raise
    except Exception as exc:
        log.info("outline call failed (%s); keeping the rule split", exc)
        return []
    entries = _outline_entries(raw)
    kept = [entry for entry in entries if _traceable(entry.title, packet)]
    if len(kept) != len(entries):
        log.info("outline: dropped %d title(s) not printed in the front matter",
                 len(entries) - len(kept))
    return kept


def request_subheadings(span: str, rows: Sequence, work_title: str,
                        client: ChatClient, language: str = "en") -> list[tuple[int, str]]:
    """Named sub-headings inside one work, as ``(line in span, title)``."""
    payload = {
        "language": language,
        "work": work_title,
        "recognizable_headings": [row.text for row in rows
                                  if row.kind == "heading"][:30],
        "lines": [{"line": row.line, "text": row.text, "kind": row.kind}
                  for row in rows],
    }
    try:
        raw = client.chat_json(
            [{"role": "user",
              "content": SUBHEADINGS_PROMPT + "\n---\n"
              + json.dumps(payload, ensure_ascii=False)}],
            retries=0,
            timeout=45,
            options={"temperature": 0, "max_tokens": 1200},
        )
    except Paused:
        raise
    except Exception as exc:
        log.info("sub-heading call failed for %r (%s)", work_title, exc)
        return []
    entries = raw.get("subheadings", []) if isinstance(raw, dict) else []
    allowed = {row.line: row for row in rows}
    out: list[tuple[int, str]] = []
    seen: set[int] = set()
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        line = entry.get("line")
        if isinstance(line, str) and line.strip().isdigit():
            line = int(line)
        if not isinstance(line, int) or isinstance(line, bool) or line not in allowed:
            continue
        if line in seen:
            continue
        title = re.sub(r"\s+", " ", str(entry.get("title") or "")).strip()[:300]
        if not title or similarity(title, allowed[line].text) < _MIN_OUTLINE_MATCH:
            continue
        seen.add(line)
        out.append((line, title))
    return out


def _refine_matches(text: str, matches: Sequence[OutlineMatch], client: ChatClient,
                    language: str) -> list[OutlineMatch]:
    """Add printed sub-headings inside large top-level works, with a hard cap."""
    lines = text.splitlines()
    out: list[OutlineMatch] = []
    refined = 0
    for index, match in enumerate(matches):
        out.append(match)
        if refined >= _MAX_REFINED_SPANS or match.entry.level != 1:
            continue
        end = matches[index + 1].line if index + 1 < len(matches) else len(lines)
        span = "\n".join(lines[match.line + 1:end])
        if len(span.split()) < _REFINE_MIN_WORDS:
            continue
        rows = [row for row in build_skeleton(span) if row.line >= 3]
        named = [row for row in rows
                 if row.kind == "heading" and len(row.text.split()) >= 2]
        if len(named) < 4:
            continue
        for line, title in request_subheadings(span, rows, match.entry.title,
                                              client, language):
            global_line = match.line + 1 + line
            if not match.line < global_line < end:
                continue
            out.append(OutlineMatch(
                entry=OutlineEntry(title=title, level=match.entry.level + 1),
                row=0, line=global_line, text=lines[global_line].strip(), score=0.8))
        refined += 1
    return sorted(out, key=lambda item: item.line)


def _dedupe_matches(matches: Sequence[OutlineMatch]) -> list[OutlineMatch]:
    by_line: dict[int, OutlineMatch] = {}
    for match in matches:
        current = by_line.get(match.line)
        if (current is None or match.score > current.score
                or (match.score == current.score
                    and match.entry.level > current.entry.level)):
            by_line[match.line] = match
    return sorted(by_line.values(), key=lambda match: match.line)


def chapters_from_matches(text: str, matches: Sequence[OutlineMatch],
                          *, body_start: int | None = None) -> list[Chapter]:
    lines = text.splitlines()
    nodes = [
        {"title": choose_title(match.entry.title, match.text),
         "level": match.entry.level, "line": match.line, "score": match.score,
         "source": "outline"}
        for match in _dedupe_matches(matches)
    ]
    # The outline can start after a work it never listed (the first story sharing the
    # collection's title is a common case). Keep that leading body instead of silently
    # discarding it.
    if body_start is not None and nodes and nodes[0]["line"] > body_start:
        gap = len("\n".join(lines[body_start:nodes[0]["line"]]).split())
        if gap >= 200:
            nodes.insert(0, {
                "title": display_title(lines[body_start].strip()) or "Opening",
                "level": 1, "line": body_start, "score": 0.6, "source": "outline-gap"})

    # Merge heading-only entries (a work title immediately followed by its first part)
    # into the next chapter. Prefix only a bare label child, so "Part I" becomes
    # "Notes from Underground: Part I" but "Part I: Underground" stays as printed.
    current_parent = ""
    for node in nodes:
        if node["level"] <= 1:
            current_parent = node["title"]
        else:
            node["parent"] = current_parent
    merged: list[dict] = []
    index = 0
    while index < len(nodes):
        node = nodes[index]
        end = nodes[index + 1]["line"] if index + 1 < len(nodes) else len(lines)
        words = len("\n".join(lines[node["line"] + 1:end]).split())
        if words < _MIN_CHAPTER_WORDS and index + 1 < len(nodes):
            following = nodes[index + 1]
            following.setdefault("parent", node["title"])
            if node["level"] < following["level"] and _GENERIC_TITLE.match(
                    following["title"]):
                following["title"] = f"{node['title']}: {following['title']}"
            index += 1
            continue
        merged.append(node)
        index += 1

    chapters: list[Chapter] = []
    for index, node in enumerate(merged):
        end = merged[index + 1]["line"] if index + 1 < len(merged) else len(lines)
        body = "\n".join(lines[node["line"] + 1:end]).strip()
        if len(body.split()) < 12:
            continue
        chapters.append(Chapter(
            title=display_title(node["title"]),
            text=body,
            confidence=0.9 if node["score"] >= 0.85 else 0.6,
            part=node.get("parent"),
            structure_source=node["source"]))
    return chapters


def resolve_book_structure(text: str, client: ChatClient | None, *,
                           language: str = "en") -> list[Chapter] | None:
    """Plan a book's chapters from its printed outline, or ``None`` to keep the rules."""
    if client is None or not getattr(client, "available", True):
        return None
    packet = front_matter_packet(text)
    if not packet.strip():
        return None
    outline = request_outline(packet, client, language)
    if len(outline) < 2:
        return None
    lines = text.splitlines()
    found = contents_lines(lines)
    skeleton = build_skeleton(text, contents_after=found[0] if found else None)
    if not skeleton:
        return None
    matches = align_outline(outline, skeleton)
    if len(matches) < 2:
        return None
    matches = _refine_matches(text, matches, client, language)
    chapters = chapters_from_matches(text, matches, body_start=skeleton[0].line)
    if len(chapters) < 2:
        return None
    # A plan that starts in the last half of the book would silently discard the rest.
    first_line = matches[0].line
    if first_line > len(lines) * 0.5:
        log.info("outline plan starts too late (line %d of %d); keeping the rule split",
                 first_line, len(lines))
        return None
    log.info("outline plan: %d matched headings -> %d chapters",
             len(matches), len(chapters))
    return chapters
