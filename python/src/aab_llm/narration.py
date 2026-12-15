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
from .provider import LLMTruncated

log = logging.getLogger("aab.llm.narration")

CHAPTER_CHARS = 2600
MIN_SPEAKER_CONFIDENCE = 0.6
# The chapter narrative-voice decision is versioned separately from the dialogue pass so
# either can be invalidated without re-running the other.
NARRATION_PROMPT_VERSION = "narration-4"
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
_SCRIPT_LINE = re.compile(r"^\s*(?:[A-Z][A-Z0-9 _-]{1,24}|[0-9]+)\s*:\s*")
_SPEECH_VERB = (
    r"(?:say|says|said|tell|tells|told|reply|replies|replied|answer|answers|answered|"
    r"ask|asks|asked|whisper|whispers|whispered|respond|responds|responded|mutter|"
    r"mutters|muttered|call|calls|called|shout|shouts|shouted|snap|snaps|snapped|"
    r"add|adds|added|continue|continues|continued|explain|explains|explained|admit|"
    r"admits|admitted|correct|corrects|corrected|introduce|introduces|introduced|"
    r"announce|announces|announced|declare|declares|declared|insist|insists|insisted|"
    r"offer|offers|offered|joke|jokes|joked|cut|cuts)\b"
)
_OTHER_TAG_AFTER = re.compile(
    r"^\s*(?:[,;:—-]\s*)?(?!I\b)(?:(?:he|she|they|we)\b|[A-Z][a-zA-Z]+)"
    r"(?:\s+[a-z]+){0,2}\s+" + _SPEECH_VERB, re.I)
_OTHER_TAG_BEFORE = re.compile(
    r"(?:(?:he|she|they)\b|[A-Z][a-zA-Z]+)\s+(?:\w+\s+)?"
    + _SPEECH_VERB + r"\s*[,:—-]?\s*$", re.I)
_NARRATOR_TAG_BEFORE = re.compile(
    r"\bI\b[^.!?]{0,80}\b" + _SPEECH_VERB + r"(?:[^.!?]{0,25}\boff\b)?[^.!?]{0,30}\s*$", re.I)
_NARRATOR_TAG_AFTER = re.compile(
    r"^\s*[,;:—-]\s*I\s+(?:\w+\s+){0,2}" + _SPEECH_VERB, re.I)


def _quotes(raw: str):
    """Yield (start, end, inner) for double-quoted spans, including an unclosed tail."""
    text = str(raw or "")
    position = 0
    while position < len(text):
        match = re.search(r"[“\"]", text[position:])
        if not match:
            break
        start = position + match.start()
        close = re.search(r"[”\"]", text[start + 1:])
        if close:
            end = start + 1 + close.start()
            yield start, end + 1, text[start + 1:end]
            position = end + 1
        else:
            yield start, len(text), text[start + 1:]
            break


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
- cast_names contains canonical character names only. The cast block lists each
  canonical name with its aliases in parentheses: resolve an alias to its canonical row
  and answer with the canonical name copied verbatim. Never invent a name.
- A character saying "I" inside quoted dialogue is not the chapter's narrative voice.
- Evidence must be verbatim from the excerpt and must tie the N| prose to that character
  with an explicit self-identification ("I, Addie, knew", "I'm Addie", "my name is
  Addie", "call me Addie") or a self-identification inside speech that the narrator
  frames ("... but I cut her off. \"I'm Addie.\"").
- A bare vocative ("Geez, Addie, ..."), a name that only appears in dialogue, a
  third-person mention, or being present in the scene is NOT proof.
- If two different characters identify themselves as the "I", leave pov_character empty.
- Prefer an N| evidence line.
- If the prose is first person but the narrator cannot be tied to the cast, return
  mode "first_person" with an empty pov_character and low confidence.
- You may use pov_label and previous_pov as context, but they are never the answer alone.
- Return no commentary outside JSON.
"""


VOICE_RETRY_PROMPT = """The chapter is told in the first person, but the narrator's name was not
identified.

Return ONLY a JSON object:
{
  "pov_character": "<a canonical name copied verbatim from cast_names, or empty>",
  "confidence": <number from 0 to 1>,
  "evidence": ["<verbatim line from the excerpt>"]
}

The narrator is the "I" of the N| lines. Use name_hints: verbatim lines where a cast
name appears. A hint counts only when the line explicitly identifies the "I" with that
name ("I'm Addie", "my name is Addie", "I, Addie, ...", "call me Addie") or quotes such a
self-identification framed by the narrator's own speech. A bare vocative, a name in
dialogue, or a third-person subject is not proof. If no name is clearly the "I", return
an empty pov_character. Never invent a name.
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
    """Canonical names only: an alias is resolved to its row, never answered as a name."""
    return _as_index(cast).names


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


def _name_hints(lines: Sequence[dict], cast: Sequence[Any],
                limit: int = 3) -> dict[str, list[str]]:
    """Verbatim lines where each canonical character appears, tagged N (prose) or D."""
    index = _as_index(cast)
    keyed = [
        ("D" if str(line.get("kind")) == "dialogue" else "N",
         " ".join(str(line.get("text") or "").split()))
        for line in lines
    ]
    hints: dict[str, list[str]] = {}
    for name in index.names:
        forms = index.forms(name)
        hits = [f"{kind}|{text}" for kind, text in keyed
                if any(_contains_name(text, form) for form in forms)]
        if hits:
            hints[name] = hits[:limit]
    return hints


def _pov_from_label(pov_label: str | None, cast: Sequence[Any] | _CastIndex) -> str | None:
    """A POV label that is exactly a cast name/alias is a strong deterministic answer."""
    index = _as_index(cast)
    return index.canonical(pov_label) if pov_label else None


_SELF_ID = (
    re.compile(r"\bI(?:'m| am)\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})"),
    re.compile(r"\bmy name is\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I),
    re.compile(r"\bI,\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})"),
    re.compile(r"\bcall me\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I),
)


def _rules_voice(lines: Sequence[dict], cast: Sequence[Any],
                 pov_label: str | None) -> ChapterVoice:
    """No-model fallback: only an explicit POV label or self-identification is trusted."""
    index = _as_index(cast)
    label = _pov_from_label(pov_label, index)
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
            name = _resolve_captured(index, captured)
            if not name:
                # The capture may include a surname or extra words; match a known prefix.
                name = next((candidate for candidate in index.names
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
    # ceil(0.4 * n), with a floor of 2 once the chapter is long enough to be noisy.
    need = max(1, (len(prose) * 2 + 4) // 5)
    if len(prose) >= 5:
        need = max(2, need)
    return hits >= need


# ---------------------------------------------------------------- strict cast ties
class _CastIndex:
    """Canonical cast with a unique alias -> canonical map.

    A duplicate alias owned by two rows resolves to None, never arbitrarily.
    """

    def __init__(self, cast: Sequence[Any]):
        self.rows: list[tuple[str, list[str]]] = []
        for row in cast:
            if isinstance(row, str):
                canonical, aliases = row.strip(), []
            else:
                canonical = str(row.get("canonical_name") or row.get("name") or "").strip()
                aliases = [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()]
            if canonical:
                self.rows.append((canonical, [canonical, *aliases]))
        self._owners: dict[str, set[str]] = {}
        self._tokens: dict[str, set[str]] = {}
        for canonical, forms in self.rows:
            tokens: set[str] = set()
            for form in forms:
                key = _name_key(form)
                if key:
                    self._owners.setdefault(key, set()).add(canonical)
                tokens.update(word for word in re.findall(r"[a-z0-9]+", form.casefold()) if word)
            self._tokens[canonical] = tokens

    @property
    def names(self) -> list[str]:
        return [canonical for canonical, _ in self.rows]

    def forms(self, canonical: str) -> list[str]:
        return next((forms for name, forms in self.rows if name == canonical), [canonical])

    def canonical(self, value: Any) -> str | None:
        key = _name_key(value)
        if not key:
            return None
        owners = self._owners.get(key) or set()
        if len(owners) == 1:
            return next(iter(owners))
        if len(owners) > 1:
            return None
        words = re.findall(r"[a-z0-9]+", str(value or "").casefold())
        if len(words) >= 2:
            matches = [name for name, tokens in self._tokens.items()
                       if all(word in tokens for word in words)]
            if len(matches) == 1:
                return matches[0]
        return None

    def contains(self, text: Any, canonical: str) -> bool:
        return any(_contains_name(text, form) for form in self.forms(canonical))


def _as_index(cast: Sequence[Any] | _CastIndex) -> _CastIndex:
    return cast if isinstance(cast, _CastIndex) else _CastIndex(cast)


def _label_key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


# Explicit first-person identification patterns, applied ONLY to non-dialogue narration
# after quoted speech has been removed. No bare comma vocative ("Focus, Addie."): in free
# indirect thought a vocative can address another character.
_TIE_PATTERNS = [
    ("i_am", re.compile(r"\bI(?:['’]m|\s+am)\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})")),
    ("my_name", re.compile(r"\bmy\s+name(?:['’]s|\s+is)\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I)),
    ("call_me", re.compile(r"\b(?:you\s+(?:can|may)\s+|just\s+|please\s+)?call\s+me\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I)),
    ("called_me", re.compile(r"\b(?:call|calls|called|calling|dub|dubs|dubbed|dubbing|nickname|nicknamed|nicknames|name|names|named|naming|refer(?:s|red)?\s+to\s+me\s+as)\s+me\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I)),
    ("go_by", re.compile(r"\bI\s+go\s+by\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I)),
    ("known_as_self", re.compile(r"\bI(?:['’]m|\s+am|\s+was)?\s+(?:also\s+)?(?:known|referred\s+to)\s+as\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})", re.I)),
    ("i_comma", re.compile(r"\bI,\s+([A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){0,2})(?=\s*(?:,|—|–|-))")),
]


def _id_matches_in(text: str):
    for kind, pattern in _TIE_PATTERNS:
        for match in pattern.finditer(text):
            yield kind, match


def _resolve_captured(index: _CastIndex, captured: str) -> str | None:
    parts = str(captured or "").replace("’", "'").split()
    for size in range(min(3, len(parts)), 0, -1):
        canonical = index.canonical(" ".join(parts[:size]))
        if canonical:
            return canonical
    return None


def _preceded_by_other_speech(text: str, start: int) -> bool:
    before = text[max(0, start - 80):start]
    return bool(re.search(
        r"(?:\b(?:he|she|they)\b|[A-Z][a-zA-Z]+)\s+(?:\w+\s+)?"
        r"(?:says|said|asks|asked|thinks|thought|claims|claimed|tells|told)\s*[,:—-]?\s*$",
        before, re.I))


def _quoted_narrator_self_ids(index: _CastIndex, raw: str):
    """Self-identification inside a quote spoken by the first-person narrator.

    Only narration lines are passed here. A quote qualifies when the surrounding
    narration frames the speech with a first-person speech verb and is not attributed to
    someone else: ``... but I cut her off. "I'm Addie."`` qualifies, ``I nodded. "I'm
    Addie," she said.`` and ``Addie said, "I'm Addie."`` do not.
    """
    hits = []
    for start, end, inner in _quotes(raw):
        prefix = re.sub(r"[.!?…]+\s*$", "", raw[:start].strip())
        suffix = raw[end:].strip()
        if _OTHER_TAG_AFTER.search(suffix) or _OTHER_TAG_BEFORE.search(prefix):
            continue
        framed = bool(_NARRATOR_TAG_BEFORE.search(prefix)
                      or _NARRATOR_TAG_AFTER.search(suffix))
        if not framed:
            continue
        for kind, match in _id_matches_in(" ".join(inner.split())):
            if _preceded_by_other_speech(inner, match.start()):
                continue
            canonical = _resolve_captured(index, match.group(1))
            if canonical:
                hits.append({"character": canonical, "tie": kind + "_quoted",
                             "line": " ".join(match.group(0).split())[:200]})
    return hits


def _strong_ties(index: _CastIndex, lines: Sequence[dict]) -> list[dict]:
    """Strict, high-precision ties between the chapter's first-person narrator and cast."""
    hits = []
    seen = set()
    for position, line in enumerate(lines):
        if line.get("kind") == "dialogue":
            continue
        raw = str(line.get("text") or "").strip()
        if not raw or _SCRIPT_LINE.match(raw):
            continue
        narration = _narration_only(raw)
        if narration and _FIRST_PERSON.search(narration):
            for kind, match in _id_matches_in(narration):
                if _preceded_by_other_speech(narration, match.start()):
                    continue
                canonical = _resolve_captured(index, match.group(1))
                if not canonical:
                    continue
                dedup = (position, canonical, kind, match.group(0).casefold())
                if dedup in seen:
                    continue
                seen.add(dedup)
                hits.append({"character": canonical, "tie": kind,
                             "line": " ".join(match.group(0).split())[:200],
                             "index": position})
        for hit in _quoted_narrator_self_ids(index, raw):
            dedup = (position, hit["character"], hit["tie"], hit["line"].casefold())
            if dedup in seen:
                continue
            seen.add(dedup)
            hits.append({**hit, "index": position})
    return hits


def label_consensus(cast: Sequence[Any] | _CastIndex,
                    chapters: Sequence[dict]) -> dict[str, str]:
    """Map a chapter label to one canonical character when strict ties agree.

    This is computed from deterministic self-ties only, never from model answers, so a
    label like "The Shadow" can be pinned to Zade even in chapters where the model is
    wrong or silent. A label with conflicting owners gets no entry.
    """
    index = _as_index(cast)
    owners: dict[str, set[str]] = {}
    for chapter in chapters:
        label = _label_key(chapter.get("label"))
        if not label:
            continue
        for hit in _strong_ties(index, chapter.get("lines") or []):
            owners.setdefault(label, set()).add(hit["character"])
    return {label: next(iter(names)) for label, names in owners.items() if len(names) == 1}



_EVIDENCE_PREFIX = re.compile(r"^\s*(?:(\d+)\s*\|\s*)?([ND])\s*\|\s*", re.I)


def _evidence_pairs(evidence: Sequence[str],
                    lines: Sequence[dict]) -> list[tuple[str, dict]]:
    """Match each evidence quote to the first line it appears in, honouring N|/D| tags."""
    pairs: list[tuple[str, dict]] = []
    for item in evidence:
        text = " ".join(str(item or "").split())
        prefix = _EVIDENCE_PREFIX.match(text)
        hint = None
        if prefix:
            hint = (prefix.group(2) or "").upper() or None
            text = text[prefix.end():]
        needle = text.strip('"\'.,;: ').casefold()
        if len(needle) < 4:
            continue
        for line in lines:
            kind = "D" if line.get("kind") == "dialogue" else "N"
            if hint and hint != kind:
                continue
            if needle in " ".join(str(line.get("text") or "").split()).casefold():
                pairs.append((needle, line))
                break
    return pairs


def _voice_from_answer(raw: dict, cast: Sequence[Any] | _CastIndex,
                       lines: Sequence[dict], excerpt: str) -> ChapterVoice:
    """Validate a primary chapter-voice answer against strict, deterministic ties.

    A claimed POV is accepted only when its evidence is first-person NARRATION and the
    same line contains an explicit self-identification for that character. A unique
    chapter-wide tie may corroborate a missing evidence tie; a conflicting tie set always
    stays unresolved. A bare vocative, a dialogue address, or a third-person mention is
    not proof.
    """
    index = _as_index(cast)
    if not isinstance(raw, dict):
        return ChapterVoice("unclear")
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

    requested = index.canonical(raw.get("pov_character"))
    if not requested:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    if confidence < MIN_VOICE_CONFIDENCE:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    tie_chars = {hit["character"] for hit in _strong_ties(index, lines)}
    if len(tie_chars) > 1:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    has_first_person_narration = False
    evidence_tie = False
    for needle, line in _evidence_pairs(evidence, lines):
        if line.get("kind") == "dialogue":
            continue
        if (_FIRST_PERSON.search(_narration_only(needle))
                or (len(needle) >= 40 and _FIRST_PERSON.search(
                    _narration_only(str(line.get("text") or ""))))):
            has_first_person_narration = True
        if requested in {hit["character"] for hit in _strong_ties(index, [line])}:
            evidence_tie = True
    if not has_first_person_narration:
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    if not evidence_tie:
        if tie_chars == {requested}:
            return ChapterVoice("first_person", requested, confidence, evidence, "llm")
        return ChapterVoice("first_person", None, confidence, evidence, "llm")
    return ChapterVoice("first_person", requested, confidence, evidence, "llm")


def _compact_voice_call(client: ChatClient, payload: dict) -> dict | None:
    """One bounded retry with only first-person prose and name hints after truncation."""
    kept = []
    for line in str(payload.get("excerpt") or "").splitlines():
        body = line.split("|", 2)[-1]
        if line.startswith("N|") and _FIRST_PERSON.search(_narration_only(body)):
            kept.append(line)
    compact = {key: payload[key]
               for key in ("cast_names", "cast", "pov_label", "previous_pov", "name_hints")
               if payload.get(key)}
    compact["excerpt"] = "\n".join(kept)[:2400] or str(payload.get("excerpt") or "")[:1800]
    compact["compact"] = True
    try:
        return client.chat_json(
            VOICE_PROMPT + "\n---\n" + json.dumps(compact, ensure_ascii=False),
            options={"temperature": 0})
    except Exception as exc:
        log.info("compact chapter voice retry failed (%s)", exc)
        return None


def _retry_chapter_pov(lines: Sequence[dict], cast: Sequence[Any] | _CastIndex,
                       client: ChatClient, excerpt: str) -> ChapterVoice | None:
    """Second, focused attempt when the model says first person but names nobody.

    The answer goes through the same strict validation as the primary one, so the retry
    cannot promote a character that only speaks in dialogue or is merely addressed.
    """
    index = _as_index(cast)
    first_person = [" ".join(str(line.get("text") or "").split())
                    for line in lines
                    if str(line.get("kind")) != "dialogue"
                    and _FIRST_PERSON.search(str(line.get("text") or ""))]
    payload = {
        "cast_names": index.names,
        "excerpt": excerpt,
        "name_hints": _name_hints(lines, index),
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
    candidate = {"mode": "first_person",
                 "pov_character": raw.get("pov_character"),
                 "confidence": raw.get("confidence"),
                 "evidence": raw.get("evidence")}
    voice = _voice_from_answer(candidate, index, lines, excerpt)
    return voice if voice.character_name else None


def _resolve_chapter_voice(index: _CastIndex, lines: Sequence[dict],
                           label_prior: str | None,
                           voice: ChapterVoice) -> ChapterVoice:
    """Apply strict ties and the label prior on top of a validated model answer."""
    if not _first_person_dominant(lines):
        if voice.mode == "first_person" and not voice.character_name:
            return ChapterVoice("unclear", None, voice.confidence, voice.evidence,
                                voice.verified_by)
        return voice
    ties = {hit["character"] for hit in _strong_ties(index, lines)}
    if len(ties) > 1:
        return ChapterVoice("first_person", None, voice.confidence, voice.evidence,
                            voice.verified_by)
    if len(ties) == 1:
        local = next(iter(ties))
        return ChapterVoice("first_person", local, max(voice.confidence, 0.8),
                            voice.evidence,
                            voice.verified_by if voice.character_name == local else "rules")
    prior = index.canonical(label_prior) if label_prior else None
    if prior:
        return ChapterVoice("first_person", prior, max(voice.confidence, 0.75),
                            voice.evidence,
                            voice.verified_by if voice.character_name == prior
                            else "label_prior")
    return voice


def analyze_chapter_voice(lines: Sequence[dict], cast: Sequence[Any],
                          client: ChatClient | None = None, *,
                          pov_label: str | None = None,
                          previous_pov: str | None = None,
                          label_prior: str | None = None,
                          context_chars: int = DEFAULT_CONTEXT_CHARS) -> ChapterVoice:
    """Decide who tells this chapter, using the whole scene as context.

    ``lines`` are ordered segment dicts with ``kind`` (``dialogue``/``narration``) and
    ``text``. The model sees both quoted dialogue and non-dialogue prose, so "I" inside a
    quote is contextual evidence, not a proxy for the narrative voice. Deterministic rules
    are a no-model fallback and a POV-label shortcut, never the authority. ``label_prior``
    is the consensus owner of this chapter's label computed from strict ties in sibling
    chapters; it outranks an unproven model answer.
    """
    index = _as_index(cast)
    names = index.names
    if not names:
        return ChapterVoice("unclear")
    excerpt = _render_voice_excerpt(lines, max(2000, int(context_chars)), names)
    if not excerpt.strip():
        return ChapterVoice("unclear")

    if client is None or not getattr(client, "available", True):
        return _rules_voice(lines, index, pov_label)

    payload = {
        "cast_names": names,
        "cast": _cast_block(cast),
        "excerpt": excerpt,
        "name_hints": _name_hints(lines, index),
    }
    if pov_label:
        payload["pov_label"] = str(pov_label)
    if previous_pov:
        payload["previous_pov"] = str(previous_pov)
    truncated = False
    try:
        raw = client.chat_json(
            VOICE_PROMPT + "\n---\n" + json.dumps(payload, ensure_ascii=False),
            options={"temperature": 0})
    except LLMTruncated:
        truncated = True
        raw = _compact_voice_call(client, payload)
    except Exception as exc:
        log.info("chapter voice check failed (%s); leaving it unresolved", exc)
        return _resolve_chapter_voice(
            index, lines, label_prior, ChapterVoice("unclear", verified_by="error"))
    if not isinstance(raw, dict):
        return _resolve_chapter_voice(
            index, lines, label_prior, ChapterVoice("unclear", verified_by="error"))

    voice = _voice_from_answer(raw, index, lines, excerpt)
    if voice.mode == "first_person" and not voice.character_name and not truncated:
        retry = _retry_chapter_pov(lines, index, client, excerpt)
        if retry is not None and retry.character_name:
            voice = retry
    return _resolve_chapter_voice(index, lines, label_prior, voice)
