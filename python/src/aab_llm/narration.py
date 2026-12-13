"""Per-chapter narration attribution for voice selection.

This module answers one narrow question: when a chapter is written in the first person,
which accepted cast member is the "I"? It never stores a separate voice identity and
never invents a voice. If the answer is uncertain the caller leaves the narration segments
unattributed, and they are read by the book's plain base voice profile.

Attribution is intentionally done by the TTS job for the chapter being rendered, not for a
whole book at ingest. One chapter, one bounded excerpt, at most one small model call.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from .characters import _as_strings
from .client import ChatClient

log = logging.getLogger("aab.llm.narration")

CHAPTER_CHARS = 2600
MIN_SPEAKER_CONFIDENCE = 0.6
# The chapter narrative-voice decision is versioned separately from the dialogue pass so
# either can be invalidated without re-running the other.
NARRATION_PROMPT_VERSION = "narration-3"
DEFAULT_CONTEXT_CHARS = 14000
MIN_VOICE_CONFIDENCE = 0.6

MODE_PROMPT = """Classify the voice of this chapter's narration.

Return ONLY a JSON object:
{
  "narration": "<first_person, third_person, dialogue_only, or unclear>",
  "evidence": ["<verbatim quote from the excerpt>"],
  "confidence": <number from 0 to 1>
}

Definitions:
- first_person: the narration speaks as "I", and that "I" is a participant in the story.
- third_person: the narration speaks from outside the cast ("he", "she", "they").
- dialogue_only: the page is essentially conversation with no narrative voice of its own.
- unclear: the excerpt is too short or too mixed to decide.

Rules:
- Every evidence quote must appear verbatim in the excerpt.
- For first_person, quote a passage where "I", "me", "my" or "myself" is outside dialogue.
- Return no commentary outside JSON.
"""

SPEAKER_PROMPT = """Identify the first-person voice of this chapter.

Return ONLY a JSON object:
{
  "character_name": "<a name copied verbatim from cast_names, or empty>",
  "evidence": ["<verbatim quote from the excerpt>"],
  "confidence": <number from 0 to 1>
}

Rules:
- Use only a name from cast_names, copied verbatim. Never invent a name.
- Every evidence quote must appear verbatim in the excerpt.
- The evidence must tie the first-person "I" to that character: self-identification
  ("I, Addie, knew", "I am Addie"), being addressed by that name, or an unambiguous
  nickname from cast_names used for the "I".
- A character who is only mentioned, addressed in dialogue, or present in the scene is
  not enough. If the link is not clear, return an empty character_name.
- A supplied pov_label is only context, never an answer by itself.
- Return no commentary outside JSON.
"""

_QUOTED = re.compile(r"[“\"][^“”\"]{1,1200}[”\"]")
_FIRST_PERSON = re.compile(r"\b(?:I|me|my|mine|myself|we|us|our|ours)\b", re.I)
_THIRD_PERSON = re.compile(
    r"\b(?:he|him|his|she|her|hers|they|them|their)\b", re.I)


@dataclass(frozen=True)
class NarrationMode:
    narration: str = "unclear"
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    verified_by: str = "fallback"


@dataclass(frozen=True)
class NarrationSpeaker:
    character_name: str | None = None
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    verified_by: str = "fallback"


def _clip(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    return value if len(value) <= limit else value[:limit] + " …"


def _narration_only(text: str) -> str:
    """Remove quoted dialogue: a character saying "I" is not the chapter's voice."""
    return _QUOTED.sub(" ", text or "")


def _name_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _name_phrase(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _contains_name(text: Any, name: Any) -> bool:
    """Whole-word/phrase match, so a short name cannot match inside another word.

    ``Mme`` must match "Mme. M.", never "summer".
    """
    phrase = _name_phrase(name)
    if not phrase:
        return False
    haystack = re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold())
    return re.search(
        rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", haystack) is not None


def _evidence_matches(evidence: Sequence[str], excerpt: str) -> bool:
    haystack = " ".join(excerpt.split()).casefold()
    for item in evidence:
        needle = " ".join(str(item).split()).casefold()
        if needle and needle in haystack:
            return True
    return False


def _first_person(evidence: Sequence[str]) -> bool:
    return any(_FIRST_PERSON.search(_narration_only(str(item))) for item in evidence)


def _first_person_sentence(text: str) -> list[str]:
    for sentence in re.split(r"(?<=[.!?])\s+", _narration_only(text)):
        if _FIRST_PERSON.search(sentence):
            return [" ".join(sentence.split())[:240]]
    return []


def _confidence(raw: Any) -> float:
    try:
        return max(0.0, min(1.0, float(raw.get("confidence") or 0.0)))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def detect_narration_mode(first_page: str, client: ChatClient | None = None) -> NarrationMode:
    """Cheap rules first; the model is consulted only for genuinely mixed pages."""
    page = _clip(first_page, CHAPTER_CHARS)
    if not page.strip():
        return NarrationMode("unclear")
    narration = _narration_only(page)
    first = len(_FIRST_PERSON.findall(narration))
    third = len(_THIRD_PERSON.findall(narration))
    quoted = sum(len(match.group(0)) for match in _QUOTED.finditer(page))
    quoted_ratio = quoted / max(1, len(page))
    if first >= 2:
        return NarrationMode("first_person", _first_person_sentence(page), 0.85, "rules")
    if first == 0 and quoted_ratio < 0.25 and third >= 2:
        return NarrationMode("third_person", [], 0.75, "rules")
    if first == 0 and quoted_ratio >= 0.5:
        return NarrationMode("dialogue_only", [], 0.75, "rules")
    if client is None or not getattr(client, "available", True):
        return NarrationMode("unclear")

    payload = {"excerpt": page}
    try:
        raw = client.chat_json(
            MODE_PROMPT + "\n---\n" + json.dumps(payload, ensure_ascii=False),
            options={"temperature": 0})
    except Exception as exc:
        log.info("narration mode check failed (%s); leaving the chapter unclear", exc)
        return NarrationMode("unclear")
    if not isinstance(raw, dict):
        return NarrationMode("unclear")
    mode = str(raw.get("narration") or "").strip().casefold()
    if mode not in {"first_person", "third_person", "dialogue_only", "unclear"}:
        return NarrationMode("unclear")
    evidence = _as_strings(raw.get("evidence"))[:3]
    if not evidence or not _evidence_matches(evidence, page):
        return NarrationMode("unclear")
    if mode == "first_person" and not _first_person(evidence):
        return NarrationMode("unclear")
    return NarrationMode(mode, evidence, _confidence(raw), "llm")


def _match_name(names: Sequence[str], value: Any) -> str | None:
    key = _name_key(value)
    if not key:
        return None
    return next((name for name in names if _name_key(name) == key), None)


def resolve_narration_speaker(chapter_text: str, cast_names: Sequence[str],
                              client: ChatClient | None = None, *,
                              pov_label: str | None = None,
                              excerpt_chars: int = CHAPTER_CHARS) -> NarrationSpeaker:
    """Identify the first-person speaker, or return no answer when it is not certain."""
    names = list(dict.fromkeys(
        str(name).strip() for name in cast_names if str(name).strip()))
    if not names:
        return NarrationSpeaker()
    excerpt = _clip(chapter_text, excerpt_chars)
    if not _FIRST_PERSON.search(_narration_only(excerpt)):
        return NarrationSpeaker()
    if client is None or not getattr(client, "available", True):
        return NarrationSpeaker()

    payload = {"excerpt": excerpt, "cast_names": names}
    if pov_label:
        payload["pov_label"] = str(pov_label)
    try:
        raw = client.chat_json(
            SPEAKER_PROMPT + "\n---\n" + json.dumps(payload, ensure_ascii=False),
            options={"temperature": 0})
    except Exception as exc:
        log.info("narration speaker check failed (%s); leaving text unattributed", exc)
        return NarrationSpeaker()
    if not isinstance(raw, dict):
        return NarrationSpeaker()

    requested = str(raw.get("character_name") or "").strip()
    match = _match_name(names, requested)
    if not match:
        return NarrationSpeaker()
    confidence = _confidence(raw)
    evidence = _as_strings(raw.get("evidence"))[:4]
    if confidence < MIN_SPEAKER_CONFIDENCE or not evidence:
        return NarrationSpeaker()
    if not _evidence_matches(evidence, excerpt):
        return NarrationSpeaker()
    if not _first_person(evidence):
        return NarrationSpeaker()
    key = _name_key(match)
    if not any(key in _name_key(item) for item in evidence):
        return NarrationSpeaker()
    return NarrationSpeaker(match, evidence, confidence, "llm")


# ---------------------------------------------------------------- chapter voice

VOICE_PROMPT = """Identify the narrative voice of this chapter.

Return ONLY a JSON object:
{
  "mode": "<first_person, third_person, mixed, dialogue_only, or unclear>",
  "pov_character": "<a name copied verbatim from cast_names, or empty>",
  "confidence": <number from 0 to 1>,
  "evidence": ["<verbatim quote from the excerpt>"]
}

Definitions:
- first_person: a character tells this chapter as "I". All non-dialogue prose is that
  character's voice and inner monologue; that character is the POV.
- third_person: an external narrator describes the chapter. Leave pov_character empty.
- mixed: the chapter switches narrative voice between scenes. Leave pov_character empty
  unless one voice clearly dominates, and explain in evidence.
- dialogue_only: the chapter is essentially quoted conversation with no narrative voice.
- unclear: the excerpt is too short or too mixed to decide.

Rules:
- Lines are shown as "D|..." for quoted dialogue and "N|..." for non-dialogue prose.
- A character saying "I" inside quoted dialogue is not the chapter's narrative voice.
- pov_character must be copied verbatim from cast_names. Never invent a name.
- Evidence must be verbatim from the excerpt and must tie the N| prose to that character:
  self-identification ("I, Addie, knew"), self-address in the narrator's own thoughts
  ("Geez, Addie, ..."), or an unambiguous nickname used for the "I".
- Prefer an N| evidence line. A dialogue line that addresses the narrator by name can
  corroborate, but a character who is only mentioned in third-person narration, only
  speaks, or is only present is not enough.
- If the prose is first person but the narrator cannot be tied to the cast, return
  mode "first_person" with an empty pov_character and low confidence.
- You may use pov_label and previous_pov as context, but they are never the answer alone.
- Return no commentary outside JSON.
"""


VOICE_RETRY_PROMPT = """The chapter is told in the first person, but the narrator's name was not
identified.

Return ONLY a JSON object:
{
  "pov_character": "<a name copied verbatim from cast_names, or empty>",
  "confidence": <number from 0 to 1>,
  "evidence": ["<verbatim line from the excerpt>"]
}

The narrator is the "I" of the N| lines. Use name_hints: verbatim lines where a cast
name appears. A hint is strong when the narrator addresses themselves ("Geez, Addie,
..."), another character addresses them, or the line otherwise ties the name to the
first-person voice. Do not pick a name that is only a third-person subject. If no name
is clearly the "I", return an empty pov_character. Never invent a name.
"""


@dataclass(frozen=True)
class ChapterVoice:
    """The chapter-level narrative voice decision.

    ``mode`` is the narrative stance; ``character_name`` is set only when the model tied
    the non-dialogue prose to one accepted cast member. ``verified_by`` records whether the
    answer came from the model, an operator POV label, or a deterministic fallback.
    """

    mode: str = "unclear"
    character_name: str | None = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    verified_by: str = "fallback"

    @property
    def bound(self) -> bool:
        return self.mode == "first_person" and bool(self.character_name)


def _cast_names(cast: Sequence[Any]) -> list[str]:
    names: list[str] = []
    for row in cast:
        if isinstance(row, str):
            candidates = [row]
        else:
            candidates = [row.get("canonical_name") or row.get("name"), *(row.get("aliases") or [])]
        for name in candidates:
            text = str(name or "").strip()
            if text and text not in names:
                names.append(text)
    return names


def _cast_block(cast: Sequence[Any]) -> str:
    rows = []
    for row in cast:
        if isinstance(row, str):
            rows.append(row)
            continue
        name = str(row.get("canonical_name") or row.get("name") or "").strip()
        if not name:
            continue
        aliases = [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()]
        role = str(row.get("role") or "").strip()
        label = f"{name} ({', '.join(aliases)})" if aliases else name
        rows.append(f"- {label}" + (f" — {role}" if role else ""))
    return "\n".join(rows)


def _take_lines(lines: Sequence[dict], budget: int) -> list[dict]:
    out: list[dict] = []
    used = 0
    for line in lines:
        size = len(str(line.get("text") or ""))
        if out and used + size > budget:
            break
        out.append(line)
        used += size
    return out


def _sample_lines(lines: Sequence[dict], budget: int,
                  names: Sequence[str] = ()) -> list[dict]:
    """Take head, tail, name-bearing lines and evenly spaced middle windows.

    A single contiguous middle block misses key lines in a long chapter (for example a
    late self-address that proves who the "I" is). Lines that mention a cast name are
    always prioritised, then the remaining budget is spread across the chapter by
    character position so the model still sees the scene's shape.
    """
    items = [line for line in lines if str(line.get("text") or "").strip()]
    total = sum(len(str(line.get("text") or "")) for line in items)
    if total <= budget:
        return list(items)
    head_budget = int(budget * 0.30)
    tail_budget = int(budget * 0.20)
    name_budget = int(budget * 0.30)
    head = _take_lines(items, head_budget)
    tail = _take_lines(list(reversed(items)), tail_budget)
    tail.reverse()
    taken = {id(line) for line in head} | {id(line) for line in tail}

    name_keys = [key for key in (_name_key(name) for name in names) if key]
    named: list[dict] = []
    used = 0
    if name_keys and name_budget:
        for line in items:
            if id(line) in taken:
                continue
            text_key = _name_key(line.get("text"))
            if not any(key in text_key for key in name_keys):
                continue
            size = len(str(line.get("text") or ""))
            if named and used + size > name_budget:
                continue
            named.append(line)
            taken.add(id(line))
            used += size

    middle_budget = max(0, budget - sum(
        len(str(line.get("text") or "")) for line in head + tail + named))
    middle_pool = [line for line in items if id(line) not in taken]
    windows = max(1, min(12, middle_budget // 400))
    window_budget = max(200, middle_budget // windows) if middle_budget else 0
    middle: list[dict] = []
    if middle_pool and middle_budget:
        sizes = [len(str(line.get("text") or "")) for line in middle_pool]
        pool_total = sum(sizes)
        for index in range(windows):
            target = pool_total * index / windows
            cursor = 0
            start = 0
            for position, size in enumerate(sizes):
                if cursor + size > target:
                    start = position
                    break
                cursor += size
            for line in _take_lines(middle_pool[start:], window_budget):
                if id(line) not in taken:
                    taken.add(id(line))
                    middle.append(line)
    order = {id(line): position for position, line in enumerate(items)}
    combined: list[dict] = []
    seen: set[int] = set()
    for line in head + named + middle + tail:
        if id(line) in seen:
            continue
        seen.add(id(line))
        combined.append(line)
    return sorted(combined, key=lambda line: order[id(line)])


def _render_voice_excerpt(lines: Sequence[dict], budget: int,
                          names: Sequence[str] = ()) -> str:
    rows = []
    for index, line in enumerate(_sample_lines(lines, budget, names), start=1):
        kind = "D" if str(line.get("kind")) == "dialogue" else "N"
        text = " ".join(str(line.get("text") or "").split())
        rows.append(f"{index}|{kind}|{text}")
    return "\n".join(rows)


def _evidence_in_excerpt(evidence: Sequence[str], excerpt: str) -> bool:
    haystack = " ".join(excerpt.split()).casefold()
    return any(
        " ".join(str(item).split()).casefold() in haystack
        for item in evidence if str(item).strip())


def _first_person_prose_evidence(evidence: Sequence[str],
                                 lines: Sequence[dict]) -> bool:
    """True when an evidence quote comes from a non-dialogue line using the first person."""
    prose = [(" ".join(str(line.get("text") or "").split()).casefold(), line)
             for line in lines if str(line.get("kind")) != "dialogue"]
    for item in evidence:
        needle = " ".join(str(item).split()).casefold()
        if not needle:
            continue
        for text, line in prose:
            if needle in text and _FIRST_PERSON.search(str(line.get("text") or "")):
                return True
    return False


def _name_in_evidence(name: str, evidence: Sequence[str]) -> bool:
    return any(_contains_name(item, name) for item in evidence)


def _has_first_person_prose(lines: Sequence[dict]) -> bool:
    return any(str(line.get("kind")) != "dialogue"
               and _FIRST_PERSON.search(str(line.get("text") or ""))
               for line in lines)


def _name_in_prose(name: str, lines: Sequence[dict]) -> bool:
    return any(
        str(line.get("kind")) != "dialogue" and _contains_name(line.get("text"), name)
        for line in lines)


def _name_hints(lines: Sequence[dict], names: Sequence[str],
                limit: int = 3) -> dict[str, list[str]]:
    """Verbatim lines where each cast name appears, tagged N (prose) or D (dialogue)."""
    keyed = [
        (_name_key(line.get("text")),
         "D" if str(line.get("kind")) == "dialogue" else "N",
         " ".join(str(line.get("text") or "").split()))
        for line in lines
    ]
    hints: dict[str, list[str]] = {}
    seen: set[str] = set()
    for name in names:
        key = _name_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        hits = [f"{kind}|{text}" for _, kind, text in keyed
                if _contains_name(text, name)]
        if hits:
            hints[str(name)] = hits[:limit]
    return hints


def _pov_from_label(pov_label: str | None, names: Sequence[str]) -> str | None:
    """A POV label that is exactly a cast name/alias is a strong deterministic answer."""
    return _match_name(names, pov_label) if pov_label else None


_SELF_ID = (
    re.compile(r"\bI(?:'m| am)\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})"),
    re.compile(r"\bmy name is\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I),
    re.compile(r"\bI,\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})"),
    re.compile(r"\bcall me\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I),
)


def _rules_voice(lines: Sequence[dict], names: Sequence[str],
                 pov_label: str | None) -> ChapterVoice:
    """No-model fallback: only an explicit POV label or self-identification is trusted."""
    label = _pov_from_label(pov_label, names)
    if label:
        return ChapterVoice("first_person", label, 0.8,
                            [f"pov_label: {pov_label}"], "pov_label")
    prose = "\n".join(str(line.get("text") or "") for line in lines
                      if str(line.get("kind")) != "dialogue")
    mode = detect_narration_mode(prose, None)
    if mode.narration != "first_person":
        return ChapterVoice(mode.narration, None, mode.confidence, mode.evidence, "rules")
    for pattern in _SELF_ID:
        for match in pattern.finditer(prose):
            captured = match.group(1).strip()
            name = _match_name(names, captured)
            if not name:
                # The capture may include a surname or extra words; match a known prefix.
                name = next((candidate for candidate in names
                             if _name_key(captured).startswith(_name_key(candidate))), None)
            if name:
                sentence = match.group(0).strip()
                return ChapterVoice("first_person", name, 0.75, [sentence], "rules")
    return ChapterVoice("first_person", None, 0.0, [], "rules")


def _first_person_dominant(lines: Sequence[dict]) -> bool:
    """The non-dialogue prose is mostly first person, so a third-person answer is wrong."""
    prose = [" ".join(str(line.get("text") or "").split()) for line in lines
             if str(line.get("kind")) != "dialogue"
             and str(line.get("text") or "").strip()]
    if not prose:
        return False
    hits = sum(1 for text in prose if _FIRST_PERSON.search(text))
    return hits >= max(2, int(len(prose) * 0.4))


def _voice_from_answer(raw: dict, names: Sequence[str], lines: Sequence[dict],
                       excerpt: str) -> ChapterVoice:
    """Validate a primary chapter-voice answer."""
    mode = str(raw.get("mode") or "").strip().casefold()
    if mode not in {"first_person", "third_person", "mixed", "dialogue_only", "unclear"}:
        return ChapterVoice("unclear")
    evidence = _as_strings(raw.get("evidence"))[:4]
    confidence = _confidence(raw)
    if not evidence or not _evidence_in_excerpt(evidence, excerpt):
        if mode == "first_person":
            return ChapterVoice("first_person", None, confidence, evidence, "llm")
        return ChapterVoice("unclear")
    if mode in {"third_person", "dialogue_only", "mixed"}:
        if _first_person_dominant(lines):
            return ChapterVoice("first_person", None, confidence, evidence, "llm")
        return ChapterVoice(mode, None, confidence, evidence, "llm")
    if mode == "unclear":
        return ChapterVoice("unclear", None, confidence, evidence, "llm")

    requested = str(raw.get("pov_character") or "").strip()
    match = _match_name(names, requested)
    if not match:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    if confidence < MIN_VOICE_CONFIDENCE:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    if not _first_person_prose_evidence(evidence, lines):
        # The model may quote a line where another character addresses the narrator by
        # name. That is valid context when the name also appears in the chapter's prose
        # and the prose really is first person; a dialogue-only name cannot be promoted.
        if not (_name_in_prose(match, lines) and _has_first_person_prose(lines)):
            return ChapterVoice("first_person", None, confidence, evidence, "llm")
    if not _name_in_evidence(match, evidence):
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    return ChapterVoice("first_person", match, confidence, evidence, "llm")


def _retry_chapter_pov(lines: Sequence[dict], names: Sequence[str],
                       client: ChatClient, excerpt: str) -> ChapterVoice | None:
    """Second, focused attempt when the model says first person but names nobody.

    The primary answer can be conservative even when the chapter is unambiguous. This
    pass gives the model only the evidence it needs: name-bearing lines and first-person
    prose. A name is accepted only when it also appears in the chapter's prose, so a
    character who merely speaks in dialogue cannot be promoted to narrator.
    """
    first_person = [" ".join(str(line.get("text") or "").split())
                    for line in lines
                    if str(line.get("kind")) != "dialogue"
                    and _FIRST_PERSON.search(str(line.get("text") or ""))]
    payload = {
        "cast_names": names,
        "excerpt": excerpt,
        "name_hints": _name_hints(lines, names),
        "first_person_lines": first_person[:12],
    }
    try:
        raw = client.chat_json(
            VOICE_RETRY_PROMPT + "\n---\n" + json.dumps(payload, ensure_ascii=False),
            options={"temperature": 0})
    except Exception as exc:
        log.info("chapter voice retry failed (%s)", exc)
        return None
    if not isinstance(raw, dict):
        return None
    match = _match_name(names, str(raw.get("pov_character") or "").strip())
    if not match or _confidence(raw) < MIN_VOICE_CONFIDENCE:
        return None
    evidence = _as_strings(raw.get("evidence"))[:4]
    if not evidence or not _evidence_in_excerpt(evidence, excerpt):
        return None
    if not _name_in_evidence(match, evidence) or not _name_in_prose(match, lines):
        return None
    if not _has_first_person_prose(lines):
        return None
    return ChapterVoice("first_person", match, _confidence(raw), evidence, "llm")


def analyze_chapter_voice(lines: Sequence[dict], cast: Sequence[Any],
                          client: ChatClient | None = None, *,
                          pov_label: str | None = None,
                          previous_pov: str | None = None,
                          context_chars: int = DEFAULT_CONTEXT_CHARS) -> ChapterVoice:
    """Decide who tells this chapter, using the whole scene as context.

    ``lines`` are ordered segment dicts with ``kind`` (``dialogue``/``narration``) and
    ``text``. The model sees both quoted dialogue and non-dialogue prose, so "I" inside a
    quote is contextual evidence, not a proxy for the narrative voice. Deterministic rules
    are a no-model fallback and a POV-label shortcut, never the authority.
    """
    names = _cast_names(cast)
    if not names:
        return ChapterVoice("unclear")
    excerpt = _render_voice_excerpt(lines, max(2000, int(context_chars)), names)
    if not excerpt.strip():
        return ChapterVoice("unclear")

    if client is None or not getattr(client, "available", True):
        return _rules_voice(lines, names, pov_label)

    payload = {
        "cast_names": names,
        "cast": _cast_block(cast),
        "excerpt": excerpt,
        "name_hints": _name_hints(lines, names),
    }
    if pov_label:
        payload["pov_label"] = str(pov_label)
    if previous_pov:
        payload["previous_pov"] = str(previous_pov)
    try:
        raw = client.chat_json(
            VOICE_PROMPT + "\n---\n" + json.dumps(payload, ensure_ascii=False),
            options={"temperature": 0})
    except Exception as exc:
        log.info("chapter voice check failed (%s); leaving it unresolved", exc)
        return ChapterVoice("unclear", verified_by="error")
    if not isinstance(raw, dict):
        return ChapterVoice("unclear", verified_by="error")

    voice = _voice_from_answer(raw, names, lines, excerpt)
    if voice.mode == "first_person" and not voice.character_name:
        retry = _retry_chapter_pov(lines, names, client, excerpt)
        if retry is not None and retry.character_name:
            return retry
    return voice
