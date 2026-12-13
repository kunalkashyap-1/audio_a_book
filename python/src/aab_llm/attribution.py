"""Chapter-level speaker attribution, one bounded LLM pass at render time.

The pass sees the whole chapter as an ordered list of narration and dialogue lines, plus
the accepted cast. It returns one cast index per line. It never chooses a voice preset:
voices stay with the existing deterministic ``voice_profiles`` mapping.

Cost and robustness rules:

* the reply is a compact ``[[line, cast_index], ...]`` array; names are accepted but not
  requested, so the model does not echo the chapter back,
* a window is sized from the provider's real context budget rather than a fixed line
  count, and a failed window shrinks before it retries,
* anything missing, malformed or out of range is left unresolved so the caller can apply
  the deterministic fallback instead of guessing,
* headings and operator corrections never enter the pass.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from aab_core import Paused

from .client import ChatClient
from .narration import detect_narration_mode
from .provider import LLMError, LLMTruncated

log = logging.getLogger("aab.llm.attribution")

PROMPT_VERSION = "attribution-4"

# Displayed line numbers start at 1 so they cannot be confused with cast index 0 (base).
LINE_BASE = 1
CONTEXT_LINES = 2
TOKENS_PER_CHAR = 0.30
# A compact ``[line, cast_index]`` pair costs roughly this many tokens. The reply budget
# matters as much as the prompt budget: a window with more lines than the model can
# answer in one reply is silently truncated or answered partially.
TOKENS_PER_LINE = 10
MIN_WINDOW_TOKENS = 64
MAX_SPLIT_DEPTH = 6
MAX_PROBLEM_RATIO = 0.25

SYSTEM_PROMPT = """You attribute speakers in one chapter of a novel.

Reply with JSON only, no prose:
{"a": [[line_number, cast_index], ...]}

Rules:
- Assign every line listed under ASSIGN. Use cast_index 0 when the line is not clearly
  spoken or narrated by a named character.
- Use only the cast indices shown. Never invent a character or a name.
- Dialogue lines (D) are quoted speech: infer the speaker from speech tags, action
  beats, forms of address and turn-taking.
- Narration lines (N) are the narrative voice. Assign a character only when the narration
  is clearly first person ("I", "me", "my") and that "I" is that character. Otherwise 0.
- If the chapter is first person and the narrator has no name in the cast, use 0 for that
  narrator's narration and dialogue.
- A line may be part of a longer paragraph split for text-to-speech; use the surrounding
  context to keep one speaker across the split.
- Context lines are shown only to help you decide; never assign them.
- Omit a line rather than guess wildly."""

VERBOSE_PROMPT = SYSTEM_PROMPT + """
If the compact array is difficult, reply with this equivalent shape instead:
{"assignments": [{"line": <line_number>, "speaker": "<cast index or exact cast name>"}]}"""


@dataclass(frozen=True)
class CastEntry:
    index: int
    character_id: str
    name: str
    aliases: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        extras = ", ".join(alias for alias in self.aliases if alias and alias != self.name)
        return f"{self.name} ({extras})" if extras else self.name


@dataclass(frozen=True)
class Line:
    ordinal: int
    kind: str
    text: str
    segment_id: str

    @property
    def number(self) -> int:
        return self.ordinal + LINE_BASE


@dataclass
class Outcome:
    # segment_id -> character_id, or None for the base voice. Unanswered lines are absent.
    assignments: dict[str, str | None] = field(default_factory=dict)
    unresolved: set[str] = field(default_factory=set)
    windows: int = 0
    status: str = "complete"
    error: str = ""

    @property
    def answered(self) -> int:
        return len(self.assignments)


def build_cast(characters: Sequence[dict]) -> list[CastEntry]:
    """One entry per accepted character, in a stable order; 0 is reserved for base."""
    entries: list[CastEntry] = []
    for index, row in enumerate(
            sorted(characters, key=lambda item: str(item.get("canonical_name", "")).casefold()),
            start=1):
        name = str(row.get("canonical_name") or "").strip()
        if not name:
            continue
        aliases = tuple(dict.fromkeys(
            str(alias).strip() for alias in (row.get("aliases") or []) if str(alias).strip()))
        entries.append(CastEntry(index, str(row["id"]), name, aliases))
    return entries


def _name_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


_FIRST_PERSON = re.compile(
    r"(?<!\w)(?:I|me|my|mine|myself|we|us|our|ours|ourselves)(?!\w)", re.IGNORECASE)


def _narration_assignable(line: Line, index: int, strict: bool) -> bool:
    """In a third-person chapter, narration may never leave the base voice.

    A small model happily labels speech tags such as "she said." with a character, which
    would read that tag in the wrong voice. The chapter's narration mode is decided
    deterministically first; only a first-person chapter lets narration change voice, and
    even there the line has to look first-person.
    """
    if index == 0 or line.kind != "narration" or not strict:
        return True
    return bool(_FIRST_PERSON.search(line.text))


def _cast_index(value: Any, entry_count: int,
                name_to_index: dict[str, int]) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        index = value
    elif isinstance(value, str):
        text = value.strip().strip('"').strip("'")
        if text.casefold() in {"base", "narrator", "narration", "none", "unknown", ""}:
            return 0
        if text.isdigit():
            index = int(text)
        else:
            index = name_to_index.get(_name_key(text))
            if index is None:
                return None
    else:
        return None
    return index if 0 <= index <= entry_count else None


def estimate_tokens(text: str) -> int:
    return max(1, int(len(text or "") * TOKENS_PER_CHAR) + 2)


def _cast_block(cast: Sequence[CastEntry]) -> str:
    lines = ["0 BASE"]
    lines.extend(f"{entry.index} {entry.label}" for entry in cast)
    return "\n".join(lines)


def _overhead_tokens(cast: Sequence[CastEntry], chapter: dict) -> int:
    return (estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(_cast_block(cast))
            + estimate_tokens(str(chapter.get("title") or "")) + 80)


def pack_windows(lines: Sequence[Line], context_tokens: int,
                 overhead: int, output_tokens: int | None = None) -> list[list[Line]]:
    """Split ordered lines into contiguous windows that fit both token budgets.

    The prompt must fit the context window *and* the reply must fit the provider's output
    cap. Ignoring the second budget is how a 146-line chapter with ``max_tokens=1200``
    produced a truncated/empty reply and then burned dozens of calls recursively splitting.
    """
    budget = max(MIN_WINDOW_TOKENS, int(context_tokens * 0.88) - overhead)
    max_lines = None
    if output_tokens:
        # Same arithmetic as ``_Session._call``: reply overhead plus one pair per line.
        max_lines = max(1, (int(output_tokens) - 64) // TOKENS_PER_LINE)
    windows: list[list[Line]] = []
    current: list[Line] = []
    used = 0
    for line in lines:
        cost = estimate_tokens(line.text) + 8  # + the reply pair for this line
        full = current and (used + cost > budget
                            or (max_lines is not None and len(current) >= max_lines))
        if full:
            windows.append(current)
            current = []
            used = 0
        current.append(line)
        used += cost
    if current:
        windows.append(current)
    return windows


def _render_window(window: Sequence[Line], all_lines: Sequence[Line],
                   cast: Sequence[CastEntry], chapter: dict) -> str:
    positions = {line.number: index for index, line in enumerate(all_lines)}
    first = positions.get(window[0].number, 0)
    last = positions.get(window[-1].number, len(all_lines) - 1)
    before = list(all_lines[max(0, first - CONTEXT_LINES):first])
    after = list(all_lines[last + 1:last + 1 + CONTEXT_LINES])

    title = str(chapter.get("title") or "").strip()
    first_number = all_lines[0].number if all_lines else None

    def rows(items: Sequence[Line]) -> str:
        return "\n".join(f"{line.number}|{line.kind[0].upper()}|{line.text}"
                         for line in items)

    def assign_rows(items: Sequence[Line]) -> str:
        out = []
        for line in items:
            text = line.text
            if title and line.number == first_number:
                # The chapter title is context for the first line, never an extra line to
                # assign: it names the chapter and the scene for the model.
                text = f"[CHAPTER TITLE: {title}] {text}"
            out.append(f"{line.number}|{line.kind[0].upper()}|{text}")
        return "\n".join(out)

    parts = [f"CHAPTER TITLE: {title or 'untitled'}"]
    if chapter.get("pov_label"):
        parts.append(f"POV HINT (context only): {chapter['pov_label']}")
    parts.append("CAST:\n" + _cast_block(cast))
    if before:
        parts.append("CONTEXT BEFORE:\n" + rows(before))
    parts.append("ASSIGN:\n" + assign_rows(window))
    if after:
        parts.append("CONTEXT AFTER:\n" + rows(after))
    return "\n\n".join(parts)


def _entries(payload: Any) -> list[Any] | None:
    if isinstance(payload, dict):
        for key in ("a", "assignments", "lines", "map", "result"):
            if key in payload:
                value = payload[key]
                if isinstance(value, dict):
                    return [[key, item] for key, item in value.items()]
                return value if isinstance(value, list) else None
        if payload and all(str(key).isdigit() for key in payload):
            return [[key, item] for key, item in payload.items()]
        return None
    return payload if isinstance(payload, list) else None


def _line_number(entry: dict) -> Any:
    for key in ("line", "line_number", "ordinal", "number", "n", "l"):
        if key in entry:
            return entry[key]
    return None


def _speaker_value(entry: dict) -> Any:
    for key in ("speaker", "cast", "cast_index", "character", "character_id", "who"):
        if key in entry:
            return entry[key]
    return None


def parse_assignments(payload: Any, window: Sequence[Line],
                      cast: Sequence[CastEntry], *,
                      strict_narration: bool = False) -> tuple[dict[int, int], list[str]]:
    """Return ``{line_number: cast_index}`` plus human-readable problems."""
    entries = _entries(payload)
    if entries is None:
        return {}, ["reply is not an assignment list"]
    valid = {line.number for line in window}
    by_number = {line.number: line for line in window}
    name_to_index: dict[str, int] = {}
    for entry in cast:
        for name in (entry.name, *entry.aliases):
            key = _name_key(name)
            if key:
                name_to_index.setdefault(key, entry.index)

    parsed: dict[int, int] = {}
    problems: list[str] = []
    for raw in entries:
        if isinstance(raw, dict):
            number, speaker = _line_number(raw), _speaker_value(raw)
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            number, speaker = raw[0], raw[1]
        else:
            problems.append(f"unreadable assignment {raw!r}")
            continue
        try:
            number = int(str(number).strip())
        except (TypeError, ValueError):
            problems.append(f"bad line number {number!r}")
            continue
        if number not in valid:
            problems.append(f"line {number} is not in this window")
            continue
        index = _cast_index(speaker, len(cast), name_to_index)
        if index is None:
            problems.append(f"line {number}: unknown speaker {speaker!r}")
            continue
        if not _narration_assignable(by_number[number], index, strict_narration):
            continue
        parsed[number] = index
    return parsed, problems


class _Session:
    def __init__(self, client: ChatClient, cast: Sequence[CastEntry], chapter: dict,
                 *, context_tokens: int, output_tokens: int, max_calls: int,
                 strict_narration: bool = False):
        self.client = client
        self.cast = cast
        self.chapter = chapter
        self.strict_narration = strict_narration
        self.context_tokens = context_tokens
        self.output_tokens = max(256, int(output_tokens or 1200))
        self.max_calls = max(1, int(max_calls))
        self.calls = 0
        self.problems = 0
        self.last_truncated = False
        self.last_empty = False

    def _call(self, window: Sequence[Line], all_lines: Sequence[Line], *,
              verbose: bool) -> dict[int, int] | None:
        self.last_truncated = False
        self.last_empty = False
        system = VERBOSE_PROMPT if verbose else SYSTEM_PROMPT
        user = _render_window(window, all_lines, self.cast, self.chapter)
        tokens = max(128, min(self.output_tokens, 64 + len(window) * 10))
        self.calls += 1
        try:
            payload = self.client.chat_json(
                [{"role": "system", "content": system},
                 {"role": "user", "content": user}],
                options={"temperature": 0, "max_tokens": tokens},
                retries=1, token_growth=False)
        except LLMTruncated:
            # A longer reply cannot fix an oversized prompt; shrink the window instead.
            self.last_truncated = True
            return None
        except LLMError as exc:
            log.info("attribution call failed: %s", exc)
            return None
        parsed, problems = parse_assignments(
            payload, window, self.cast, strict_narration=self.strict_narration)
        if problems:
            self.problems += len(problems)
            log.info("attribution reply had %d problem(s): %s",
                     len(problems), "; ".join(problems[:3]))
        if not parsed:
            # A valid but empty assignment list is not a transport failure: the model
            # looked at the window and declined to name a speaker for any line. Treating
            # it as a failure is what made a narration-only chapter split 35 times.
            self.last_empty = not problems
            return None
        if problems and len(problems) > max(2, int(len(window) * MAX_PROBLEM_RATIO)):
            return None
        return parsed

    def solve(self, lines: Sequence[Line], all_lines: Sequence[Line],
              context_tokens: int, depth: int = 0) -> dict[int, int]:
        if not lines or depth > MAX_SPLIT_DEPTH or self.calls >= self.max_calls:
            return {}
        windows = pack_windows(lines, context_tokens,
                               _overhead_tokens(self.cast, self.chapter),
                               output_tokens=self.output_tokens)
        solved: dict[int, int] = {}
        for window in windows:
            if self.calls >= self.max_calls:
                break
            has_dialogue = any(line.kind == "dialogue" for line in window)
            answer = self._call(window, all_lines, verbose=False)
            empty = self.last_empty
            # A narration-only window that came back empty needs no verbose retry: the
            # base voice is already the right answer.
            if (answer is None and not self.last_truncated and (has_dialogue or not empty)
                    and self.calls < self.max_calls):
                answer = self._call(window, all_lines, verbose=True)
                empty = empty or self.last_empty
            if answer is not None:
                solved.update(answer)
                continue
            if empty and not has_dialogue:
                # Nothing here can leave the base voice, so the model's refusal is the
                # correct answer. Recording base keeps the chapter "complete" instead of
                # splitting a narration-only window until the call budget runs out.
                solved.update({line.number: 0 for line in window})
                continue
            if empty and depth >= 1:
                # The model keeps declining to place dialogue even in a smaller window;
                # the deterministic ingest guess is better than burning more calls.
                continue
            if len(window) <= 1:
                continue
            mid = len(window) // 2
            smaller = max(MIN_WINDOW_TOKENS, int(context_tokens * 0.6))
            solved.update(self.solve(window[:mid], all_lines, smaller, depth + 1))
            solved.update(self.solve(window[mid:], all_lines, smaller, depth + 1))
        return solved


def attribute_chapter(*, client: ChatClient, context_tokens: int, output_tokens: int,
                      chapter: dict, segments: Sequence[dict],
                      characters: Sequence[dict], max_calls: int = 40,
                      protected: set[str] | None = None) -> Outcome:
    """Attribute narration and dialogue lines in one chapter.

    ``segments`` are ``chapter_segments`` rows; ``protected`` holds segment ids that must
    not be changed (operator corrections). Headings and protected lines are skipped.
    """
    protected = protected or set()
    cast = build_cast(characters)
    outcome = Outcome()
    if not cast:
        outcome.status = "skipped"
        outcome.error = "no accepted cast"
        return outcome

    lines = [
        Line(ordinal=int(row["ordinal"]), kind=str(row["kind"]), text=str(row["text"]),
             segment_id=str(row["id"]))
        for row in segments
        if row["kind"] in {"narration", "dialogue"} and row["id"] not in protected
    ]
    if not lines:
        outcome.status = "skipped"
        outcome.error = "no assignable lines"
        return outcome

    narration_text = "\n\n".join(str(row["text"]) for row in segments
                                 if row["kind"] == "narration")
    first_person = detect_narration_mode(narration_text).narration == "first_person"
    session = _Session(client, cast, chapter, context_tokens=context_tokens,
                       output_tokens=output_tokens, max_calls=max_calls,
                       strict_narration=not first_person)
    try:
        solved = session.solve(lines, lines, context_tokens)
    except Paused:
        raise
    except Exception as exc:  # a chapter must never block a render by itself
        log.warning("attribution pass failed: %s", exc)
        outcome.status = "failed"
        outcome.error = str(exc)[:400]
        outcome.windows = session.calls
        outcome.unresolved = {line.segment_id for line in lines}
        return outcome

    by_number = {line.number: line for line in lines}
    by_index = {entry.index: entry.character_id for entry in cast}
    for number, index in solved.items():
        line = by_number.get(number)
        if line is None:
            continue
        outcome.assignments[line.segment_id] = by_index.get(index) if index else None
    outcome.unresolved = {line.segment_id for line in lines
                          if line.segment_id not in outcome.assignments}
    outcome.windows = session.calls
    if not outcome.assignments:
        outcome.status = "failed"
        outcome.error = "no assignment accepted"
    elif outcome.unresolved:
        outcome.status = "partial"
    log.info("attribution %s: %d/%d lines in %d call(s) (%s)",
             chapter.get("title") or chapter.get("id"), outcome.answered, len(lines),
             session.calls, outcome.status)
    return outcome
