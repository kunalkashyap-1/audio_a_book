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
