"""LLM character discovery and final cast verification.

The deterministic extractor in :mod:`aab_story` is deliberately recall-oriented: a
capitalised word that recurs can become a candidate. That is cheap and safe as a *candidate
generator*, but it produces false positives such as ``God`` in "even God would say ...".
``resolve_cast()`` is the authority: one strict, temperature-zero LLM call accepts or
rejects each candidate using short context snippets, canonicalises names, and returns the
voice persona hints used for preset selection.

``extract_characters()`` and ``find_base_characters()`` remain available for the legacy
full-book OCR path and as a last-resort candidate source. ``merge_characters()`` is used
when that last-resort set is fed into verification.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from aab_core import Paused
from aab_llm.client import ChatClient
from .provider import LLMAuthError, LLMTruncated

log = logging.getLogger("aab.llm.characters")


@dataclass(frozen=True)
class LLMCharacter:
    name: str
    role: str | None = None
    description: str | None = None
    aliases: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    # Voice casting hints produced by the verification call. Kept as a plain dict so it can
    # be stored directly in ``characters.persona``/``voice_profiles.persona``.
    persona: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    verified_by: str = "llm"
    # The name the deterministic extractor used. Dialogue attribution still runs on that
    # form, so it must map to the canonical name even when the LLM cleans it up.
    candidate_name: str | None = None


@dataclass(frozen=True)
class CastCandidate:
    name: str
    aliases: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    context: tuple[str, ...] = ()
    role: str | None = None
    score: float = 0.0
    speech_hits: int = 0
    source: str = "heuristic"          # heuristic | llm | web


@dataclass(frozen=True)
class ResolvedCast:
    characters: list[LLMCharacter] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    fallback: bool = False
    # Names the model never decided and a retry could not resolve. Kept separate from
    # ``rejected`` so an omission is never mistaken for an explicit "not a character".
    unresolved: list[str] = field(default_factory=list)


CHARACTERS_PROMPT = """You are a careful literary analyst. Given this text from the beginning of the book, list the named characters of the story, most prominent first.
Return ONLY a JSON array of objects: {"name": "Character Name", "role": "protagonist/antagonist/side character/etc", "description": "one sentence", "aliases": ["Other Name"], "evidence": ["A memorable quote from the text that shows the character"]}.
If you cannot determine the cast, return [].
"""

BASE_CHARACTERS_PROMPT = """You are a careful literary analyst. Given web-search results about the book "{title}", build a base cast of named characters of the story.
Return ONLY a JSON array of objects: {"name": "Character Name", "role": "protagonist/antagonist/side character/etc", "description": "one sentence", "aliases": ["Other Name"], "evidence": ["A snippet that shows the character"]}.
"""

VERIFY_CAST_PROMPT = """You are the final casting editor for an audiobook. Decide which candidate names are REAL STORY CHARACTERS.

You will receive JSON with a "candidates" list and a "text_sample". Decide using the supplied context snippets, evidence and text sample. A real character speaks, is spoken to, or clearly takes part in the story. Reject common nouns, places, headings, exclamations, profanity, idioms and metaphorical uses. A name in a phrase like "even X would say ..." is NOT a character. Evidence must show the name acting as a person, not merely being mentioned.

Return ONLY a JSON object with this shape:
{
  "decisions": [
    {
      "input_name": "<copy one candidate name here, verbatim>",
      "accept": <true or false>,
      "canonical_name": "<corrected spelling, or empty to keep input_name>",
      "role": "<short role>",
      "description": "<one short sentence>",
      "aliases": ["<other name from the text>"],
      "evidence": ["<quote from the supplied text>"],
      "voice": {
        "gender_presentation": "<f, m, or unknown>",
        "gender_confidence": <number from 0 to 1>,
        "age_band": "<child, young, adult, or older>",
        "accent_hint": "<us, gb, other, or unknown>",
        "notes": ["<at most three short style words>"]
      },
      "reason": "<short reason>"
    }
  ],
  "additional_characters": []
}

Rules:
- Copy input_name verbatim from one of the candidates. Never copy a name from these instructions.
- Include exactly one decision for EVERY candidate. Rejections still need a decision with "accept": false.
- Use canonical_name only to fix a partial name; leave it empty to accept input_name as-is.
- gender_presentation is a VOICE CASTING cue inferred from the text, not a claim about identity. Use unknown unless the text is clear.
- You may add up to five missed characters in additional_characters, but only with verbatim quoted evidence from the text sample.
- Never invent a character without quoted support. Return no commentary outside JSON.
"""

# A first pass is deliberately strict so profanity and metaphors do not become voices.
# Real named people can still be rejected when the model only sees a mention in the sample,
# so a second, narrower pass re-checks the high-signal names with a wider text window.
SECOND_CHANCE_PROMPT = """You are reviewing names that a first casting pass rejected or left
undecided. Decide whether each one is a REAL STORY CHARACTER.

A real character is a named person who speaks, is spoken to, is addressed, or is clearly
referenced as part of the story's cast. A character may be referenced without speaking.
Reject common nouns, places, headings, exclamations, profanity, idioms, metaphorical uses,
and names that are only mentioned as a concept.

The ``context`` and ``evidence`` fields for each candidate are verbatim excerpts from this
book. They count as evidence even when the name does not appear in ``text_sample``.

Return ONLY a JSON object with this shape:
{
  "decisions": [
    {
      "input_name": "<copy one candidate name here, verbatim>",
      "accept": <true or false>,
      "canonical_name": "<corrected spelling, or empty to keep input_name>",
      "role": "<short role>",
      "description": "<one short sentence>",
      "aliases": ["<other name from the text>"],
      "evidence": ["<quote from the supplied text>"],
      "voice": {
        "gender_presentation": "<f, m, or unknown>",
        "gender_confidence": <number from 0 to 1>,
        "age_band": "<child, young, adult, or older>",
        "accent_hint": "<us, gb, other, or unknown>",
        "notes": ["<at most three short style words>"]
      },
      "reason": "<short reason>"
    }
  ],
  "additional_characters": []
}

Rules:
- Copy input_name verbatim from one of the candidates. Never copy a name from these instructions.
- Include exactly one decision for EVERY candidate. Rejections still need a decision with "accept": false.
- Use canonical_name only to fix a partial name; leave it empty to accept input_name as-is.
- gender_presentation is a VOICE CASTING cue inferred from the text, not a claim about identity. Use unknown unless the text is clear.
- Return no commentary outside JSON.
"""

# Keep the verification prompt inside small local models' context windows: one good quote
# and one context window per candidate is enough to judge "even God would say ...".
_EVIDENCE_PER_CANDIDATE = 1
_EVIDENCE_CHARS = 180
_CONTEXT_CHARS = 220
_SAMPLE_CHARS = 4000
_SECOND_CHANCE_SAMPLE_CHARS = 4000
SECOND_CHANCE_SCORE = 100.0
_ADDITIONAL_LIMIT = 5
EVIDENCE_LIMIT = 8

# Words that recur with a capital letter but are almost never story participants. This is
# only used when no LLM verdict is available; a real model decision can still accept them
# when the text proves otherwise (e.g. a character literally named Death).
NEVER_CHARACTERS = {
    "god", "fuck", "fucking", "jesus", "christ", "damn", "hell", "shit", "society",
    "thought", "death", "love", "life", "fate", "destiny", "hope", "fear", "money",
    "nobody", "somebody", "everybody", "everything", "nothing", "yes", "no", "okay",
    "please", "thanks", "sorry", "what", "why", "well", "now", "then",
}
_HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "lady",
               "lord", "captain", "colonel"}
_IDIOM_PATTERNS = (
    # "even God would say" is an idiom; "was that even Daya texting me?" is literal.
    r"\beven\s+{name}\s+(?:would|could|might|must|should|can)\b",
    r"\b{name}\s+forbid\b",
    r"\bwhat\s+the\s+{name}\b",
    r"\boh\s+{name}\b",
    r"\bfor\s+{name}'?s\s+sake\b",
)


def _is_accepted(value: Any, *, default: bool = False) -> bool:
    """Interpret a model's accept flag strictly; missing/unknown means reject."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().casefold() in {"true", "yes", "1"}


def _name_key(value: Any) -> str:
    """Loose key for matching a model's canonicalised input_name to a candidate."""
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()
    tokens = [token for token in text.split() if token not in _HONORIFICS]
    return " ".join(tokens) or text


def _is_obvious_noncharacter(candidate: CastCandidate) -> bool:
    # A name the deterministic attributor actually saw speaking is stronger evidence than
    # the idiom list. This keeps a character literally named "Death" castable while still
    # dropping "even God would say ...".
    if candidate.speech_hits > 0:
        return False
    name = candidate.name.casefold()
    if name in NEVER_CHARACTERS:
        return True
    context = " ".join(candidate.context)
    return any(re.search(pattern.format(name=re.escape(name)), context, re.I)
               for pattern in _IDIOM_PATTERNS)


def _as_strings(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v)[:200] for v in value if str(v).strip()]
    return []


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _norm(value: str) -> str:
    return " ".join(value.split()).casefold()


def _to_character(entry: dict) -> LLMCharacter | None:
    name = str(entry.get("name") or "").strip()
    if not name:
        return None
    return LLMCharacter(
        name=name,
        role=str(entry.get("role"))[:80] if entry.get("role") else None,
        description=str(entry.get("description"))[:300] if entry.get("description") else None,
        aliases=_as_strings(entry.get("aliases")),
        evidence=_as_strings(entry.get("evidence"))[:8],
    )


def extract_characters(text: str, client: ChatClient, limit: int = 20) -> list[LLMCharacter]:
    """Extract the cast from the first pages of the book text."""
    entries = client.chat_json(CHARACTERS_PROMPT + "\n---\n" + text[:12000],
                               options={"temperature": 0})
    if not isinstance(entries, list):
        log.warning("cast extraction returned non-list JSON")
        return []
    return [c for c in (_to_character(e) for e in entries if isinstance(e, dict)) if c][:limit]


def find_base_characters(title: str, web_text: str, client: ChatClient,
                         limit: int = 5) -> list[LLMCharacter]:
    """Build a base cast from web-search results about the book."""
    if not web_text.strip():
        return []
    prompt = BASE_CHARACTERS_PROMPT.replace("{title}", title) + "\n---\n" + web_text[:6000]
    entries = client.chat_json(prompt, options={"temperature": 0})
    if not isinstance(entries, list):
        log.warning("base-cast extraction returned non-list JSON")
        return []
    return [c for c in (_to_character(e) for e in entries if isinstance(e, dict)) if c][:limit]


def merge_characters(llm_chars: list[LLMCharacter],
                     base_chars: list[LLMCharacter]) -> list[LLMCharacter]:
    """Union of the LLM cast and the web-search base set (dedup by name, case-insensitive)."""
    merged = list(llm_chars)
    seen = {c.name.casefold() for c in merged}
    for char in base_chars:
        if char.name.casefold() not in seen:
            merged.append(char)
            seen.add(char.name.casefold())
    return merged


def _persona_from(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        value = {}
    gender = str(value.get("gender_presentation") or value.get("gender") or "").strip().lower()
    if gender in {"f", "female", "woman", "feminine"}:
        gender = "f"
    elif gender in {"m", "male", "man", "masculine"}:
        gender = "m"
    else:
        gender = "unknown"
    try:
        confidence = float(value.get("gender_confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    age = str(value.get("age_band") or "adult").strip().lower()
    if age not in {"child", "young", "adult", "older"}:
        age = "adult"
    accent = str(value.get("accent_hint") or "unknown").strip().lower()
    if accent not in {"us", "gb", "other", "unknown"}:
        accent = "unknown"
    notes = _as_strings(value.get("notes"))[:3]
    return {
        "role": "character",
        "gender_presentation": gender,
        "gender_confidence": round(confidence, 2),
        # Only an LLM answer may hard-constrain voice gender. Deterministic text cues are
        # deliberately not used here: on real prose they confuse the two leads of a
        # romance/dual-POV book, so they would confidently pick the wrong voice.
        "gender_source": "llm" if gender in {"f", "m"} else "unknown",
        "age_band": age,
        "accent_hint": accent,
        "notes": notes,
        "verified_by": "llm",
    }


def _fallback_resolved(candidates: Sequence[CastCandidate], *, fallback: bool = True
                       ) -> ResolvedCast:
    """Keep candidates on model failure, minus obvious idioms/profanity/abstract nouns."""
    out: list[LLMCharacter] = []
    rejected: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.name.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        if _is_obvious_noncharacter(candidate):
            rejected.append(candidate.name)
            continue
        persona = {
            "role": candidate.role or "character",
            "gender_presentation": "unknown",
            "gender_confidence": 0.0,
            "gender_source": "unknown",
            "age_band": "adult",
            "accent_hint": "unknown",
            "notes": [],
            "verified_by": "fallback",
        }
        out.append(LLMCharacter(
            name=candidate.name,
            role=candidate.role,
            aliases=list(candidate.aliases),
            evidence=list(candidate.evidence),
            persona=persona,
            confidence=0.5,
            verified_by="fallback",
            candidate_name=candidate.name,
        ))
    return ResolvedCast(out, rejected, fallback=fallback)


# Verification is batched: a verbose or reasoning model can blow the output budget on a
# 24-candidate book, and one truncated call used to discard every verified character.
# Small batches keep each answer bounded; a failed batch degrades only that batch.
CAST_BATCH_SIZE = 8
_MAX_SPLIT_DEPTH = 3

GENDER_PASS_PROMPT = """You are casting an audiobook. For each named character, infer the
character's gender presentation from the supplied snippets.

Return ONLY a JSON object with this shape:
{"characters": [
  {"name": "<copy the input name verbatim>",
   "gender": "<f, m, or unknown>",
   "gender_confidence": <number from 0 to 1>,
   "aliases": ["<other name or nickname for this same person>"]}
]}

Rules:
- Use f or m only when the snippets clearly show it (pronouns, how others address or
  describe the character, or the character's own body or role).
- Never infer gender from the spelling of a name.
- Use unknown when the snippets do not settle it.
- Merge obvious nicknames and short forms of the same person into aliases.
- Include exactly one entry per input name. Return no commentary outside JSON.
"""


def _chunks(items: Sequence[Any], size: int) -> list[list[Any]]:
    return [list(items[index:index + size]) for index in range(0, len(items), size)]


def _verify_payload(candidates: Sequence[CastCandidate], sample_text: str, *,
                    prompt: str = VERIFY_CAST_PROMPT,
                    sample_chars: int = _SAMPLE_CHARS) -> str:
    # Small local models sometimes copy names from the schema examples. Repeating the
    # candidate list in plain text keeps the answer anchored to this book.
    candidate_line = "CANDIDATE NAMES (copy input_name verbatim from these): " + ", ".join(
        candidate.name for candidate in candidates)
    payload = {
        "candidates": [
            {
                "name": candidate.name,
                "aliases": list(candidate.aliases[:6]),
                "role": candidate.role or "character",
                "score": round(candidate.score, 2),
                "speech_hits": candidate.speech_hits,
                "evidence": [_clip(item, _EVIDENCE_CHARS)
                             for item in candidate.evidence[:_EVIDENCE_PER_CANDIDATE]],
                "context": [_clip(item, _CONTEXT_CHARS)
                            for item in candidate.context[:_EVIDENCE_PER_CANDIDATE]],
                "source": candidate.source,
            }
            for candidate in candidates
        ],
        "text_sample": _clip(sample_text, sample_chars),
    }
    return (candidate_line + "\n\n" + prompt
            + "\n---\n" + json.dumps(payload, ensure_ascii=False))


def _parse_verify_response(raw: Any) -> tuple[list, list]:
    if isinstance(raw, dict):
        entries = raw.get("decisions", raw.get("characters", []))
        additional = raw.get("additional_characters", [])
    elif isinstance(raw, list):
        entries, additional = raw, []
    else:
        raise ValueError("cast verification returned neither an object nor a list")
    if not isinstance(entries, list) or not isinstance(additional, list):
        raise ValueError("cast verification decisions must be lists")
    return entries, additional


def _apply_decisions(candidates: Sequence[CastCandidate], entries: list, additional: list,
                     sample_text: str
                     ) -> tuple[list[LLMCharacter], list[str], int, set[str], list[str]]:
    by_input = {candidate.name.casefold(): candidate for candidate in candidates}
    loose: dict[str, CastCandidate] = {}
    for candidate in candidates:
        for name in (candidate.name, *candidate.aliases):
            loose.setdefault(_name_key(name), candidate)

    accepted: list[LLMCharacter] = []
    rejected: list[str] = []
    decided: set[str] = set()
    seen_names: set[str] = set()
    matched = 0
    sample_norm = _norm(sample_text)

    def add(character: LLMCharacter) -> None:
        key = character.name.casefold()
        if key and key not in seen_names:
            seen_names.add(key)
            accepted.append(character)

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        input_name = str(entry.get("input_name") or "").strip()
        if not input_name:
            continue
        candidate = by_input.get(input_name.casefold()) or loose.get(_name_key(input_name))
        if candidate is None:
            continue
        matched += 1
        decided.add(candidate.name.casefold())
        # Small models emit "false"/0 as often as a real boolean; anything not explicitly
        # true is a rejection. This is the last line of defence for "God"/"Fuck".
        if not _is_accepted(entry.get("accept")):
            rejected.append(candidate.name)
            continue
        # A model can be talked into "God" by a direct address. The deterministic filter is
        # generic and applies to LLM accepts as well as fallback rows.
        if _is_obvious_noncharacter(candidate):
            rejected.append(candidate.name)
            continue
        canonical = str(entry.get("canonical_name") or "").strip()[:200] or candidate.name
        evidence = _as_strings(entry.get("evidence")) or list(candidate.evidence)
        if candidate.source == "web":
            # Web results are a name hint, not proof. Require the name in the book sample.
            names = [canonical, *candidate.aliases]
            if not any(_norm(name) in sample_norm for name in names if name):
                rejected.append(candidate.name)
                continue
        persona = _persona_from(entry.get("voice"))
        persona["role"] = str(entry.get("role") or candidate.role or "character")[:80]
        try:
            confidence = float(entry.get("confidence") or 0.8)
        except (TypeError, ValueError):
            confidence = 0.8
        add(LLMCharacter(
            name=canonical,
            role=str(entry.get("role") or candidate.role or "character")[:80],
            description=str(entry.get("description"))[:300]
            if entry.get("description") else None,
            aliases=_as_strings(entry.get("aliases")) or list(candidate.aliases),
            evidence=evidence[:EVIDENCE_LIMIT],
            persona=persona,
            confidence=max(0.0, min(1.0, confidence)),
            verified_by="llm",
            candidate_name=candidate.name,
        ))

    blocked = {_name_key(name) for name in rejected}
    blocked.update(_name_key(name) for candidate in candidates
                   for name in (candidate.name, *candidate.aliases))
    for entry in additional[:_ADDITIONAL_LIMIT]:
        if not isinstance(entry, dict) or not _is_accepted(entry.get("accept"), default=True):
            continue
        name = str(entry.get("canonical_name") or entry.get("name") or "").strip()[:200]
        aliases = _as_strings(entry.get("aliases"))
        evidence = _as_strings(entry.get("evidence"))
        if not name or not evidence:
            continue
        if name.casefold() in NEVER_CHARACTERS:
            continue
        # A model must not undo its own rejection by moving the same name into the
        # additional list with the same idiom quote as evidence.
        if any(_name_key(value) in blocked for value in (name, *aliases)):
            continue
        # Additional characters must be grounded in a verbatim quote from the sample.
        if not any(_norm(quote) in sample_norm for quote in evidence):
            continue
        persona = _persona_from(entry.get("voice"))
        persona["role"] = str(entry.get("role") or "character")[:80]
        add(LLMCharacter(
            name=name,
            role=str(entry.get("role") or "character")[:80],
            description=str(entry.get("description"))[:300]
            if entry.get("description") else None,
            aliases=aliases,
            evidence=evidence[:EVIDENCE_LIMIT],
            persona=persona,
            confidence=0.8,
            verified_by="llm",
            candidate_name=name,
        ))

    missing = [candidate.name for candidate in candidates
               if candidate.name.casefold() not in decided]
    return accepted, rejected, matched, decided, missing


def _verify_batch(candidates: Sequence[CastCandidate], client: ChatClient,
                  sample_text: str, depth: int = 0, *,
                  prompt: str = VERIFY_CAST_PROMPT,
                  sample_chars: int = _SAMPLE_CHARS,
                  allow_fallback: bool = True,
                  retry_missing: bool = True
                  ) -> tuple[list[LLMCharacter], list[str], bool, list[str]]:
    """Verify one batch. Returns ``(accepted, rejected, fell_back, unresolved)``.

    A truncated answer is split in half and retried, so a model that is merely too
    verbose for eight candidates can still verify four at a time. An answer that omits a
    candidate is retried separately: only an explicit ``accept: false`` is a rejection.
    ``allow_fallback=False`` is used by the second-chance pass, which must never turn an
    unresolved name into a fallback voice.
    """
    def fallback_result() -> tuple[list[LLMCharacter], list[str], bool, list[str]]:
        fallback = _fallback_resolved(candidates)
        return fallback.characters, fallback.rejected, True, []

    def unresolved_result() -> tuple[list[LLMCharacter], list[str], bool, list[str]]:
        return [], [candidate.name for candidate in candidates], False, [
            candidate.name for candidate in candidates]

    try:
        raw = client.chat_json(
            _verify_payload(candidates, sample_text, prompt=prompt,
                            sample_chars=sample_chars),
            options={"temperature": 0, "max_tokens": 5200})
        entries, additional = _parse_verify_response(raw)
    except LLMAuthError:
        raise
    except LLMTruncated as exc:
        if len(candidates) <= 1 or depth >= _MAX_SPLIT_DEPTH:
            log.warning("cast verification truncated at depth %d (%s); %s for %d names",
                        depth, exc, "falling back" if allow_fallback else "leaving undecided",
                        len(candidates))
            return fallback_result() if allow_fallback else unresolved_result()
        middle = len(candidates) // 2
        log.warning("cast verification truncated; splitting %d candidates into %d + %d",
                    len(candidates), middle, len(candidates) - middle)
        left = _verify_batch(candidates[:middle], client, sample_text, depth + 1,
                             prompt=prompt, sample_chars=sample_chars,
                             allow_fallback=allow_fallback,
                             retry_missing=retry_missing)
        right = _verify_batch(candidates[middle:], client, sample_text, depth + 1,
                              prompt=prompt, sample_chars=sample_chars,
                              allow_fallback=allow_fallback,
                              retry_missing=retry_missing)
        return (left[0] + right[0], left[1] + right[1], left[2] or right[2],
                left[3] + right[3])
    except Paused:
        raise
    except Exception as exc:
        log.warning("cast verification failed (%s); %s", exc,
                    "using heuristic candidates" if allow_fallback
                    else "keeping the first-pass result")
        return fallback_result() if allow_fallback else unresolved_result()

    accepted, rejected, matched, decided, missing = _apply_decisions(
        candidates, entries, additional, sample_text)
    # An answer that decides none of the supplied names is a model failure (small models
    # sometimes echo the schema examples). A single-name retry gets one more chance before
    # the batch falls back, because omission is common with terse router models.
    if candidates and matched == 0:
        if retry_missing and len(candidates) == 1 and depth < _MAX_SPLIT_DEPTH:
            log.info("cast verification omitted %s; retrying that name alone",
                     candidates[0].name)
            retry = _verify_batch(candidates, client, sample_text, depth + 1,
                                  prompt=prompt, sample_chars=sample_chars,
                                  allow_fallback=allow_fallback, retry_missing=False)
            return (accepted + retry[0], rejected + retry[1], retry[2], retry[3])
        log.warning("cast verification decided none of the %d candidates", len(candidates))
        return fallback_result() if allow_fallback else unresolved_result()

    if missing and retry_missing:
        missing_keys = {name.casefold() for name in missing}
        missing_candidates = [candidate for candidate in candidates
                              if candidate.name.casefold() in missing_keys]
        log.info("cast verification omitted %d of %d names; retrying them separately",
                 len(missing_candidates), len(candidates))
        if len(missing_candidates) <= 1:
            left = _verify_batch(missing_candidates, client, sample_text, depth + 1,
                                 prompt=prompt, sample_chars=sample_chars,
                                 allow_fallback=allow_fallback, retry_missing=True)
            right = ([], [], False, [])
        else:
            middle = len(missing_candidates) // 2
            left = _verify_batch(missing_candidates[:middle], client, sample_text,
                                 depth + 1, prompt=prompt, sample_chars=sample_chars,
                                 allow_fallback=allow_fallback, retry_missing=True)
            right = _verify_batch(missing_candidates[middle:], client, sample_text,
                                  depth + 1, prompt=prompt, sample_chars=sample_chars,
                                  allow_fallback=allow_fallback, retry_missing=True)
        return (accepted + left[0] + right[0], rejected + left[1] + right[1],
                left[2] or right[2], left[3] + right[3])

    if missing:
        # A second-chance call is allowed to leave names undecided; the first-pass result
        # already rejected them and must not be replaced by a fallback voice.
        return accepted, rejected, False, missing

    return accepted, rejected, False, []


def _preferred_role(first: str | None, second: str | None) -> str:
    """Keep a specific role over a generic one when two alias rows are merged."""
    first = str(first or "").strip()
    second = str(second or "").strip()
    generic = {"", "character", "base", "narration"}
    if first.casefold() in generic and second.casefold() not in generic:
        return second
    if second.casefold() in generic and first.casefold() not in generic:
        return first
    return first or second or "character"


def _gender_confidence(persona: dict) -> float:
    try:
        return float(persona.get("gender_confidence") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _merge_persona(canonical: dict, others: Sequence[dict]) -> dict:
    """Merge persona hints without ever downgrading a known gender to unknown."""
    persona = dict(canonical or {})
    for other in others:
        other = dict(other or {})
        other_gender = str(other.get("gender_presentation") or "unknown").lower()
        current_gender = str(persona.get("gender_presentation") or "unknown").lower()
        if other_gender in {"f", "m"}:
            if current_gender not in {"f", "m"}:
                persona.update({
                    "gender_presentation": other_gender,
                    "gender_confidence": other.get("gender_confidence", 0.0),
                    "gender_source": other.get("gender_source", "llm"),
                })
                current_gender = other_gender
            elif other_gender == current_gender:
                if _gender_confidence(other) > _gender_confidence(persona):
                    persona["gender_confidence"] = other.get("gender_confidence")
                    persona["gender_source"] = other.get("gender_source",
                                                        persona.get("gender_source"))
            elif _gender_confidence(other) > _gender_confidence(persona):
                log.warning("alias merge found conflicting genders (%s vs %s); keeping the "
                            "more confident one", current_gender, other_gender)
                persona.update({
                    "gender_presentation": other_gender,
                    "gender_confidence": other.get("gender_confidence", 0.0),
                    "gender_source": other.get("gender_source", "llm"),
                })
                current_gender = other_gender
        for key in ("age_band", "accent_hint"):
            if (str(persona.get(key) or "").lower() in {"", "unknown"}
                    and str(other.get(key) or "").lower() not in {"", "unknown"}):
                persona[key] = other[key]
        notes = list(dict.fromkeys(
            [*(persona.get("notes") or []), *(other.get("notes") or [])]))
        persona["notes"] = notes[:3]
        if (str(persona.get("verified_by") or "").lower() != "llm"
                and str(other.get("verified_by") or "").lower() == "llm"):
            persona["verified_by"] = "llm"
    return persona


def _merge_group(members: Sequence[LLMCharacter]) -> LLMCharacter:
    """Merge one alias cluster into a single character row."""
    alias_keys = [
        {_name_key(name) for name in (member.name, *member.aliases) if _name_key(name)}
        for member in members
    ]
    # Prefer a name that is not merely another member's alias. Addie is an alias of
    # Adeline, so Adeline survives even if the model also accepted Addie separately.
    owners = [
        index for index, member in enumerate(members)
        if not any(_name_key(member.name) in alias_keys[other]
                   for other in range(len(members)) if other != index)
    ]
    pool = owners or list(range(len(members)))
    canonical_index = max(
        pool, key=lambda index: (members[index].confidence, len(members[index].evidence),
                                 -index))
    canonical = members[canonical_index]
    others = [member for index, member in enumerate(members) if index != canonical_index]

    aliases: list[str] = []
    seen_aliases = {_name_key(canonical.name)}
    for member in members:
        for alias in [member.name, *member.aliases]:
            key = _name_key(alias)
            if key and key not in seen_aliases:
                seen_aliases.add(key)
                aliases.append(alias)

    evidence = list(dict.fromkeys(
        [*canonical.evidence, *(item for member in others for item in member.evidence)]))
    role = canonical.role
    for member in others:
        role = _preferred_role(role, member.role)
    description = canonical.description or next(
        (member.description for member in others if member.description), None)
    persona = _merge_persona(canonical.persona or {},
                             [member.persona or {} for member in others])
    verified_by = "llm" if any(
        str(member.verified_by or "").lower() == "llm" for member in members) else (
        canonical.verified_by or "fallback")
    return LLMCharacter(
        name=canonical.name,
        role=role,
        description=description,
        aliases=aliases[:12],
        evidence=evidence[:EVIDENCE_LIMIT],
        persona=persona,
        confidence=max(member.confidence for member in members),
        verified_by=verified_by,
        candidate_name=canonical.candidate_name or canonical.name,
    )


def _merge_alias_clusters(characters: Sequence[LLMCharacter]) -> list[LLMCharacter]:
    """Union characters whose names or aliases refer to the same person."""
    characters = list(characters)
    if len(characters) < 2:
        return characters
    keys = [
        {_name_key(name) for name in (char.name, *char.aliases) if _name_key(name)}
        for char in characters
    ]
    parent = list(range(len(characters)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left, right = find(left), find(right)
        if left != right:
            parent[right] = left

    for left in range(len(characters)):
        for right in range(left + 1, len(characters)):
            if keys[left] & keys[right]:
                union(left, right)

    groups: dict[int, list[int]] = {}
    for index in range(len(characters)):
        groups.setdefault(find(index), []).append(index)
    return [_merge_group([characters[index] for index in group])
            for group in groups.values()]


def _gender_entries(raw: Any) -> list:
    if isinstance(raw, dict):
        entries = raw.get("characters", raw.get("decisions", []))
    else:
        entries = raw
    return entries if isinstance(entries, list) else []


def _fill_missing_genders(characters: list[LLMCharacter],
                          candidates: Sequence[CastCandidate], sample_text: str,
                          client: ChatClient) -> None:
    """Second chance for gender and aliases when verification left them unknown.

    This is still the LLM's answer, just a much smaller question than full cast
    verification, so it survives routers that truncate long JSON responses. The answer is
    the only thing allowed to hard-constrain voice gender; no spelling or pronoun heuristic
    is used as a substitute.
    """
    pending = [char for char in characters
               if str((char.persona or {}).get("gender_presentation") or "unknown").lower()
               not in {"f", "m"}]
    if not pending:
        return
    lookup: dict[str, CastCandidate] = {}
    for candidate in candidates:
        for name in (candidate.name, *candidate.aliases):
            lookup.setdefault(_name_key(name), candidate)
    positions = {_name_key(char.name): index for index, char in enumerate(characters)}
    batches = _chunks(pending, CAST_BATCH_SIZE)
    while batches:
        batch = batches.pop(0)
        items: list[dict] = []
        for char in batch:
            candidate = (lookup.get(_name_key(char.candidate_name or char.name))
                         or lookup.get(_name_key(char.name)))
            snippets: list[str] = []
            if candidate is not None:
                snippets = [_clip(item, _CONTEXT_CHARS)
                            for item in (*candidate.context[:2], *candidate.evidence[:1])]
            if not snippets:
                snippets = [_clip(sample_text, _CONTEXT_CHARS)]
            items.append({"name": char.name, "snippets": snippets})
        try:
            raw = client.chat_json(
                GENDER_PASS_PROMPT + "\n---\n"
                + json.dumps({"characters": items}, ensure_ascii=False),
                options={"temperature": 0, "max_tokens": min(900, CAST_BATCH_SIZE * 100)},
            )
        except LLMAuthError:
            raise
        except LLMTruncated:
            # Split multi-name batches on tight output budgets; a lone name stays unknown.
            if len(batch) > 1:
                middle = len(batch) // 2
                batches[0:0] = [batch[:middle], batch[middle:]]
            else:
                log.info("gender pass truncated for one name; keeping it unknown")
            continue
        except Paused:
            raise
        except Exception as exc:
            log.info("gender pass failed (%s); keeping unknown gender", exc)
            continue
        by_name = {_name_key(char.name): char for char in batch}
        answered: set[str] = set()
        for entry in _gender_entries(raw):
            if not isinstance(entry, dict):
                continue
            char = by_name.get(_name_key(entry.get("name")))
            if char is None:
                continue
            gender = str(entry.get("gender") or entry.get("gender_presentation") or "")
            gender = gender.strip().lower()
            gender = {"female": "f", "woman": "f", "male": "m", "man": "m"}.get(
                gender, gender)
            if gender not in {"f", "m"}:
                continue
            answered.add(_name_key(char.name))
            try:
                confidence = float(entry.get("gender_confidence")
                                   or entry.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            confidence = max(0.0, min(1.0, confidence))
            persona = dict(char.persona or {})
            persona.update({
                "gender_presentation": gender,
                "gender_confidence": round(confidence, 2),
                "gender_source": "llm",
            })
            aliases = list(dict.fromkeys(
                [*char.aliases, *_as_strings(entry.get("aliases"))]))
            index = positions.get(_name_key(char.name))
            if index is None:
                continue
            characters[index] = LLMCharacter(
                name=char.name, role=char.role, description=char.description,
                aliases=aliases, evidence=list(char.evidence), persona=persona,
                confidence=char.confidence, verified_by=char.verified_by,
                candidate_name=char.candidate_name,
            )
        # A model that silently drops names from its JSON answer must not leave them
        # unknown forever. Retry only the omitted names, one at a time if necessary.
        still = [char for char in batch if _name_key(char.name) not in answered]
        if still:
            if len(batch) == 1:
                log.info("gender pass left %s unknown", still[0].name)
            elif len(still) > 1:
                middle = len(still) // 2
                batches[0:0] = [still[:middle], still[middle:]]
            else:
                batches.insert(0, still)
    remaining = [char.name for char in characters
                 if str((char.persona or {}).get("gender_presentation") or "unknown").lower()
                 not in {"f", "m"}]
    if remaining:
        log.info("gender still unknown after retry: %s", ", ".join(remaining))


def _second_chance_candidates(candidates: Sequence[CastCandidate], rejected: list[str],
                              unresolved: list[str]) -> list[CastCandidate]:
    """High-signal names worth a second, wider-context verification pass."""
    unresolved_keys = {_name_key(name) for name in unresolved}
    review_keys = {_name_key(name) for name in [*rejected, *unresolved]}
    picked: list[CastCandidate] = []
    for candidate in candidates:
        key = _name_key(candidate.name)
        if key not in review_keys or _is_obvious_noncharacter(candidate):
            continue
        if (key in unresolved_keys or candidate.score >= SECOND_CHANCE_SCORE
                or candidate.speech_hits > 0):
            picked.append(candidate)
    return picked


def _unique_names(names: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = _name_key(name)
        if key and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def resolve_cast(candidates: Sequence[CastCandidate], client: ChatClient | None = None,
                 *, sample_text: str = "", limit: int = 24) -> ResolvedCast:
    """Final cast authority: verify candidates in small batches and attach persona hints.

    A malformed response or provider failure falls back only for the affected batch and
    sets ``fallback=True`` so the caller can decide whether to fail (``required`` mode) or
    keep the deterministic cast (``auto`` mode). Authentication failures are never treated
    as a fallback. Explicit rejections are final unless a high-signal name is re-checked by
    the wider second-chance pass.
    """
    if len(candidates) > limit:
        log.warning("cast verification limited to %d of %d candidates; the rest will be "
                    "left unattributed", limit, len(candidates))
    candidates = list(candidates)[:limit]
    if not candidates and not sample_text.strip():
        return ResolvedCast()
    if client is None or not getattr(client, "available", True):
        return _fallback_resolved(candidates)

    accepted: list[LLMCharacter] = []
    rejected: list[str] = []
    unresolved: list[str] = []
    fallback = False
    # A sample-only call still matters: the model can add characters the deterministic
    # candidate generator missed. _verify_batch handles an empty candidate list without
    # applying the "decided none of the candidates" failure rule.
    batches = _chunks(candidates, CAST_BATCH_SIZE) or ([[]] if sample_text.strip() else [])
    for batch in batches:
        batch_accepted, batch_rejected, batch_fallback, batch_unresolved = _verify_batch(
            batch, client, sample_text)
        accepted.extend(batch_accepted)
        rejected.extend(batch_rejected)
        unresolved.extend(batch_unresolved)
        fallback = fallback or batch_fallback

    review = _second_chance_candidates(candidates, rejected, unresolved)
    if review:
        log.info("cast second chance: reviewing %d high-signal names individually",
                 len(review))
        # A batch call lets one verbose answer drown out a quiet character. A focused
        # single-name call sees that candidate's own context and dialogue quotes, which is
        # what recovers characters mentioned outside the opening sample.
        for candidate in review:
            second_accepted, second_rejected, _, second_unresolved = _verify_batch(
                [candidate], client, sample_text, prompt=SECOND_CHANCE_PROMPT,
                sample_chars=_SECOND_CHANCE_SAMPLE_CHARS, allow_fallback=False,
                retry_missing=False)
            accepted.extend(second_accepted)
            rejected.extend(second_rejected)
            unresolved.extend(second_unresolved)

    # Canonical names and aliases can both collide across batches. Merge first, then keep
    # the first row for any remaining duplicate canonical name.
    merged = _merge_alias_clusters(accepted)
    deduped: list[LLMCharacter] = []
    seen: set[str] = set()
    for char in merged:
        key = char.name.casefold()
        if key and key not in seen:
            seen.add(key)
            deduped.append(char)

    if deduped:
        _fill_missing_genders(deduped, candidates, sample_text, client)
        # The gender pass may discover another nickname; merge once more so a late alias
        # cannot leave the same person with two voices.
        merged = _merge_alias_clusters(deduped)
        deduped = []
        seen = set()
        for char in merged:
            key = char.name.casefold()
            if key and key not in seen:
                seen.add(key)
                deduped.append(char)

    accepted_keys: set[str] = set()
    for char in deduped:
        accepted_keys.add(_name_key(char.name))
        accepted_keys.add(_name_key(char.candidate_name or ""))
        accepted_keys.update(_name_key(alias) for alias in char.aliases)
    rejected = [name for name in _unique_names(rejected)
                if _name_key(name) not in accepted_keys]
    unresolved = [name for name in _unique_names(unresolved)
                  if _name_key(name) not in accepted_keys]

    log.info("cast verification: %d accepted, %d rejected, %d unresolved, fallback=%s",
             len(deduped), len(rejected), len(unresolved), fallback)
    return ResolvedCast(deduped, rejected, fallback=fallback, unresolved=unresolved)
