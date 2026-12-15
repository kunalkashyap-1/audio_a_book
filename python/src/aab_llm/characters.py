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
from dataclasses import dataclass, field, replace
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
  "additional_characters": [
    {"canonical_name": "<name>", "role": "<short role>", "aliases": [],
     "evidence": ["<verbatim quote from the text sample>"],
     "voice": {"gender_presentation": "<f, m, or unknown>",
               "gender_confidence": <number from 0 to 1>}}
  ]
}

Rules:
- Copy input_name verbatim from one of the candidates. Never copy a name from these instructions.
- Include exactly one decision for EVERY candidate. Rejections still need a decision with "accept": false.
- Use canonical_name only to fix a partial name; leave it empty to accept input_name as-is.
- gender_presentation is a VOICE CASTING cue inferred from the text, not a claim about identity. Every accepted decision and additional character must include it (f, m or unknown) with gender_confidence. Use unknown unless the text is clear, and never infer it from the spelling of a name.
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
  "additional_characters": [
    {"canonical_name": "<name>", "role": "<short role>", "aliases": [],
     "evidence": ["<verbatim quote from the text sample>"],
     "voice": {"gender_presentation": "<f, m, or unknown>",
               "gender_confidence": <number from 0 to 1>}}
  ]
}

Rules:
- Copy input_name verbatim from one of the candidates. Never copy a name from these instructions.
- Include exactly one decision for EVERY candidate. Rejections still need a decision with "accept": false.
- Use canonical_name only to fix a partial name; leave it empty to accept input_name as-is.
- gender_presentation is a VOICE CASTING cue inferred from the text, not a claim about identity. Every accepted decision and additional character must include it (f, m or unknown) with gender_confidence. Use unknown unless the text is clear, and never infer it from the spelling of a name.
- Return no commentary outside JSON.
"""

# Keep the verification prompt inside small local models' context windows: one good quote
# and one context window per candidate is enough to judge "even God would say ...".
_EVIDENCE_PER_CANDIDATE = 1
_CONTEXTS_PER_CANDIDATE = 3
_EVIDENCE_CHARS = 180
_CONTEXT_CHARS = 220
# An alias is a name, not a word the model saw nearby. These are English function
# words; the capitalisation and in-text checks below catch the rest in any language.
_ALIAS_STOPWORDS = frozenset(
    "the a an and or but nor of to in on at for with by from as is are was were be "
    "been being it its this that these those he him his she her hers they them their "
    "there here who whom whose what which when where why how not no yes do does did "
    "done have has had will would can could should may might must very so such than "
    "then too also just only own same other another".split())


def _word_in(text: str, phrase: str) -> bool:
    """Whole-word/phrase presence (``Mme`` must not match inside ``summer``)."""
    haystack = re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold())
    needle = re.sub(r"[^a-z0-9]+", " ", str(phrase or "").casefold()).strip()
    if not needle:
        return False
    return re.search(
        rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


# ---------------------------------------------------------------- source-grounded names
_HYPHEN_BREAK = re.compile(r"(?<=[A-Za-z])[-\u00ad]\s*\n?\s*(?=[a-z])")


def _match_text(value: Any) -> str:
    """Matching view: OCR line-break hyphenation (``Ivano- vitch``) is joined.

    Without this, a fragment of a wrapped word looks like a cast member: ``Fyo- dorovna``
    yields ``Fyo``, ``Masta- kovitch`` yields ``Masta``, ``Ivano- vitch`` yields ``Ivano``.
    """
    return _HYPHEN_BREAK.sub("", str(value or ""))


_FRONT = re.compile(
    r"^\s*(?:©|copyright\b|all rights reserved|isbn\b|printed in\b|first published\b|"
    r"published by\b|project gutenberg|the project gutenberg|ebook\b|e-book\b|"
    r"contents\s*$|table of contents|title\s*[:.]|author\s*[:.]|translat(?:ed|or) by\b|"
    r"preface by\b|introduction by\b|cover (?:design|art)|interior design|"
    r"www\.|https?://|set in\b|manufactured in\b|distributed by\b|dedicat\w*|"
    r"acknowledg\w*|also by\b|release date\b|language\b|credits\b)", re.I)
_TOC = re.compile(r"^\s*[A-Z][^.!?]{0,70}?\s*(?:\.{2,}|[_\s]{2,})\s*\d{1,4}\s*$")
_RIGHTS = re.compile(r"©|all rights reserved|isbn|project gutenberg", re.I)
_FRONT_MARKERS = re.compile(
    r"(?:©|all rights reserved|\bisbn\b|first edition|printed in|project gutenberg|"
    r"\bcontents\b\s+(?:prologue|chapter|part|\d)|acknowledg|dedicat|"
    r"by arrangement with|no part of this book)", re.I)


def _front_matterish(snippet: Any) -> bool:
    """True for copyright/dedication/TOC snippets that must not judge a character."""
    return bool(_FRONT_MARKERS.search(str(snippet or "")[:600]))


def _body_text(text: str) -> str:
    """Book body: no Project Gutenberg boilerplate, leading copyright page or TOC.

    Front matter pollutes cast evidence (a copyright line made ``Part``/``All`` aliases
    of Viktor Frankl, a TOC made ``Letter`` an alias of Walton). Conservative: it only
    skips the leading block and the trailing licence.
    """
    body = str(text or "")
    match = re.search(r"\*\*\*\s*START OF[^\n]*\n", body, re.I)
    if match:
        body = body[match.end():]
    match = re.search(r"\*\*\*\s*END OF", body, re.I)
    if match:
        body = body[:match.start()]
    lines = body.splitlines()
    start = 0
    for index, line in enumerate(lines[:250]):
        stripped = line.strip()
        if not stripped:
            continue
        if _FRONT.search(stripped) or _TOC.search(stripped) or _RIGHTS.search(stripped):
            continue
        if len(stripped) >= 180:
            start = index
            break
    return "\n".join(lines[start:])


def _phrase_re(name: Any) -> str:
    tokens = [re.escape(token)
              for token in re.split(r"\s+", str(name or "").strip()) if token]
    return r"[\s\-]+".join(tokens)


def _name_re(name: Any, flags: int = 0):
    tokens = [re.escape(token)
              for token in re.split(r"\s+", str(name or "").strip()) if token]
    if not tokens:
        return None
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(tokens) + r"(?![A-Za-z0-9])",
                      flags)


_LOC_BEFORE = re.compile(
    r"(?i)\b(?:in|to|from|at|of|near|across|around|outside|inside|leave|leaving|left|"
    r"visit|reached|toward|towards|via|through|into|out\s+of|rid|settle\s+in|"
    r"settled\s+in|born\s+in|live\s+in|lived\s+in|coming\s+to|return\s+to|returned\s+to)"
    r"\s*$")
_PLACE_AFTER = re.compile(
    r"\s*(?:Manor|House|Hall|Home|Estate|Castle|Palace|Tower|Street|St\.|Avenue|Ave\.|"
    r"Road|Rd\.|Lane|Drive|Boulevard|Blvd\.|Court|Place|Square|Park|Bridge|Station|"
    r"Airport|City|Town|Village|County|River|Lake|Mountain|Island|Bay|Forest|Woods|"
    r"University|College|School|Hospital|Church|Cathedral|Inn|Hotel|Club|Cafe|"
    r"Restaurant|Company|Corp\.|Corporation|Inc\.|Academy|Prison|Camp)\b", re.I)
_FAMILY_WORDS = re.compile(
    r"\b(?:son|daughter|father|mother|dad|mom|parent|child|brother|sister|sibling|"
    r"wife|husband|spouse|uncle|aunt|cousin|nephew|niece|grandson|granddaughter|"
    r"grandfather|grandmother|grandpa|grandma|in\-law|stepson|stepdaughter|"
    r"stepfather|stepmother|married|widow|ex\-wife|ex\-husband)\b", re.I)
_SPEECH_VERB_WORD = re.compile(
    r"\b(?:said|says|asked|asks|replied|replies|answered|cried|shouted|whispered|"
    r"murmured|muttered|added|exclaimed|observed|remarked)\b", re.I)


def _heading_like(line: str, name: str) -> bool:
    stripped = str(line or "").strip()
    if not stripped or len(stripped) > 100:
        return False
    if re.match(r"^\s*" + _phrase_re(name) + r"\b[^\n]{0,50}\d+\s*$", stripped, re.I):
        return True
    if stripped.isupper():
        return True
    if re.match(r"^\s*" + _phrase_re(name) + r"\s*(?:$|[_:—–\-])", stripped, re.I):
        return True
    words = stripped.split()
    return (len(words) <= 5 and not re.search(r"[.!?\"”]\s*$", stripped)
            and not re.search(r"\b(?:said|says|asked|cried|replied|thought)\b",
                              stripped, re.I))


def _has_speech_use(name: str, text: str) -> bool:
    """A common-word name that is actually used as a speaker (``Will said``) survives."""
    pattern = _name_re(name)
    if not pattern:
        return False
    haystack = _match_text(text)
    for match in pattern.finditer(haystack):
        if (_SPEECH_VERB_WORD.search(haystack[max(0, match.start() - 40):match.start()])
                or _SPEECH_VERB_WORD.search(haystack[match.end():match.end() + 40])):
            return True
    return False


def _name_stats(name: str, text: str) -> dict:
    out = {"total": 0, "frag": 0, "heading": 0, "mid": 0, "det": 0, "lower": 0,
           "verbish": 0}
    pattern = _name_re(name)
    if not pattern or not text:
        return out
    haystack = _match_text(text)
    matches = list(pattern.finditer(haystack))
    out["total"] = len(matches)
    for match in matches:
        before = haystack[max(0, match.start() - 28):match.start()]
        after = haystack[match.end():match.end() + 28]
        if re.search(r"[-\u00ad]\s*$", before) or re.match(r"^[-\u00ad]", after):
            out["frag"] += 1
            continue
        # OCR swaps a letter for a capital that then looks like a name
        # (``would Uke me``, ``Vasya Ufted his head``): modal before + object after
        # is a verb slot, not a name.
        if (re.search(r"\b(?:would|should|could|can|must|may|might|will|shall)\s+$",
                      before, re.I)
                and re.match(r"\s+(?:me|him|her|them|it|us|you|my|your|his|the|a|an)\b",
                             after, re.I)):
            out["verbish"] += 1
        line_start = haystack.rfind("\n", 0, match.start()) + 1
        line_end = haystack.find("\n", match.start())
        line = haystack[line_start: line_end if line_end >= 0 else len(haystack)]
        before_line = haystack[line_start:match.start()]
        tail = re.split(r"(?<=[.!?])\s+", before_line)[-1]
        sentence_initial = not tail.strip(' "\'“”‘’')
        if sentence_initial:
            if _heading_like(line, name):
                out["heading"] += 1
        else:
            out["mid"] += 1
        if re.search(r"(?:\b(?:the|a|an|his|her|my|your|their|our|this|that|"
                     r"these|those|some|any)\b[^.!?\n]{0,24})$", before, re.I):
            out["det"] += 1
    if str(name) != str(name).lower():
        low_pattern = re.compile(
            r"(?<![A-Za-z0-9])" + _phrase_re(str(name).lower()) + r"(?![A-Za-z0-9])")
        out["lower"] = len(low_pattern.findall(haystack))
    return out


def _name_like(name: str, text: str, *, strict_descriptor: bool = False
               ) -> tuple[bool, str]:
    """Deterministic proper-name check: present in body, not fragment/heading/common word."""
    stats = _name_stats(name, text)
    if stats["total"] == 0:
        return False, "absent-from-body"
    if stats["total"] == stats["frag"]:
        return False, "hyphen-fragment-only"
    if stats["total"] == stats["heading"]:
        return False, "heading-only"
    if (stats["lower"] >= max(4, 2 * stats["total"])
            and not _has_speech_use(name, text)):
        return False, f"common-word({stats['lower']} lower/{stats['total']})"
    if stats["mid"] == 0 and stats["total"] == 2:
        return False, "sentence-initial-only"
    if stats["verbish"] >= max(2, 0.6 * stats["total"]):
        return False, f"verb-slot({stats['verbish']}/{stats['total']})"
    if (strict_descriptor and stats["det"] >= max(2, 0.6 * stats["total"])
            and stats["total"] - stats["det"] < 2):
        return False, "descriptor-only"
    return True, "ok"


def _place_like(name: str, text: str) -> bool:
    pattern = _name_re(name)
    if not pattern:
        return True
    haystack = _match_text(text)
    occurrences = list(pattern.finditer(haystack))
    if len(occurrences) < 3:
        return False
    hits = 0
    for match in occurrences:
        if (_LOC_BEFORE.search(haystack[max(0, match.start() - 30):match.start()])
                or _PLACE_AFTER.match(haystack[match.end():match.end() + 40])):
            hits += 1
    return hits / len(occurrences) >= 0.85


def _variant_of(left: str, right: str) -> bool:
    a = re.findall(r"[a-z0-9]+", _match_text(str(left or "")).casefold())
    b = re.findall(r"[a-z0-9]+", _match_text(str(right or "")).casefold())
    if not a or not b:
        return False
    return set(a) <= set(b) or set(b) <= set(a)


_IRREALIS = re.compile(
    r"\b(?:if|would|would-be|should|suppose|supposing|imagine|wish|pretend\w*|"
    r"as if|as though|not|never|no one|nobody|instead of|rather than|might have|"
    r"could have|name of|call(?:ed|s)? (?:her|him|them|it)|the late)\b", re.I)


def _pair_proof(left: str, right: str, quote: str) -> str | None:
    """Proof kind when the quote itself ties two names as the same person.

    Hypothetical/negated/heading phrasing is refused: ``"I should like to see Madame
    Polzunkov"`` is a wish about a would-be wife, not an identity statement.
    """
    text = _match_text(_norm(quote))
    if not text or len(text) < 5:
        return None
    for a, b in ((left, right), (right, left)):
        for match in re.finditer(
                r"(?<![a-z0-9])" + _phrase_re(a) + r"[\s\-]+" + _phrase_re(b)
                + r"(?![a-z0-9])", text, re.I):
            before = text[max(0, match.start() - 70):match.start()]
            after = text[match.end():match.end() + 40]
            if _IRREALIS.search(before) or re.match(r"['’]s\b", after):
                continue
            if _FAMILY_WORDS.search(text[max(0, match.start() - 40):match.end() + 40]):
                continue
            return "full-name"
    left_matches = list(_name_re(left, re.I).finditer(text)) if _name_re(left) else []
    right_matches = list(_name_re(right, re.I).finditer(text)) if _name_re(right) else []
    for x in left_matches:
        for y in right_matches:
            low, high = sorted((x.start(), y.start()))
            if max(x.end(), y.end()) - min(x.start(), y.start()) > 110:
                continue
            near = text[max(0, low - 100):min(len(text), max(x.end(), y.end()) + 110)]
            if not re.search(
                    r"\b(?:alias|aliases|aka|also\s+known\s+as|known\s+as|real\s+name|"
                    r"actual\s+name|true\s+name|undercover|cover\s+name|secret\s+identity|"
                    r"goes\s+by|go\s+by|call(?:s|ed|ing)?\s+me|my\s+name\s+is|"
                    r"name(?:'s|’s|\s+is)|nickname|nicknamed|dubbed|disguis\w*|"
                    r"pretend\w*\s+to\s+be|pose\w*\s+as|different\s+name)\b", near, re.I):
                continue
            if _IRREALIS.search(near):
                continue
            if _FAMILY_WORDS.search(text[low:high]):
                continue
            return "alias-cue"
    return None


def _quote_in_source(quote: str, text: str) -> bool:
    needle = _norm(_match_text(str(quote or ""))).strip('"\'.,;:()[] ')
    if len(needle) < 8:
        return False
    return needle[:140] in _norm(_match_text(text))


def _alias_supported(clean: str, group_names: Sequence[str], quotes: Sequence[str],
                     text: str) -> tuple[bool, str]:
    """Every alias needs source-grounded support; the model's word alone is not proof."""
    ok, why = _name_like(clean, text, strict_descriptor=True)
    if not ok:
        return False, why
    if _place_like(clean, text):
        return False, "place-like"
    haystack = _match_text(text)
    pattern = _name_re(clean)
    occurrences = list(pattern.finditer(haystack)) if pattern else []
    for name in group_names:
        if not re.search(
                r"(?<![A-Za-z0-9])" + _phrase_re(name) + r"\s+" + _phrase_re(clean)
                + r"(?![A-Za-z0-9])", haystack, re.I) and not re.search(
                r"(?<![A-Za-z0-9])" + _phrase_re(clean) + r"\s+" + _phrase_re(name)
                + r"(?![A-Za-z0-9])", haystack, re.I):
            continue
        # Adjacency alone is weak (``Vasya Ufted his head``: OCR verb after a name).
        # Accept it only when the alias also stands on its own as a name elsewhere.
        pair = _name_re(f"{name} {clean}")
        reverse = _name_re(f"{clean} {name}")
        paired = ((len(list(pair.finditer(haystack))) if pair else 0)
                  + (len(list(reverse.finditer(haystack))) if reverse else 0))
        if len(occurrences) - paired >= 1:
            return True, "direct-pair-independent"
    for quote in quotes or []:
        if not _quote_in_source(quote, text):
            continue
        normalized = _norm(_match_text(quote))
        if _norm(clean) not in normalized:
            continue
        if any(_norm(name) in normalized for name in group_names):
            if any(_pair_proof(name, clean, quote) for name in group_names):
                return True, "identity-quote"
    for name in group_names:
        if _variant_of(clean, name):
            return True, "name-variant"
    return False, "unproven"


def _hygienic_characters(characters: Sequence[LLMCharacter], text: str
                         ) -> tuple[list[LLMCharacter], list[str]]:
    """Drop accepted names that are not proper names; salvage their real-name aliases."""
    body = _body_text(text)
    kept: list[LLMCharacter] = []
    salvaged: list[str] = []
    for character in characters:
        forms = [character.name, *character.aliases]
        if len(character.name.strip()) < 2 or character.name[:1].islower():
            log.info("cast hygiene: dropped %r (not a proper name)", character.name)
            for alias in character.aliases:
                stats = _name_stats(alias, body)
                if stats["total"] >= 3 and stats["mid"] >= 2:
                    salvaged.append(alias)
            continue
        primary_ok, primary_why = _name_like(character.name, body)
        if not primary_ok and primary_why == "absent-from-body":
            # A formal name can be absent while the text uses the bare surname
            # ("Mr. Darcy" when every line says "Darcy").
            surname_ok, _ = _name_like(character.name.split()[-1], body)
            if surname_ok:
                primary_ok, primary_why = True, "surname-present"
        form_ok = any(_name_like(form, body)[0] for form in forms)
        # An absent formal name ("Mr. Darcy" when the text says "Darcy") is a naming
        # variant. A common word / heading / verb-slot is evidence the row itself is noise,
        # even when one of its aliases happens to be a real name ("Hang" with "Kurtz").
        if ((primary_ok or (primary_why == "absent-from-body" and form_ok))
                and not all(_place_like(form, body) for form in forms)):
            kept.append(character)
            continue
        why = primary_why if not primary_ok else "place-like"
        log.info("cast hygiene: dropped %r (%s)", character.name, why)
        for alias in character.aliases:
            stats = _name_stats(alias, body)
            if stats["total"] >= 3 and stats["mid"] >= 2:
                salvaged.append(alias)
    return kept, salvaged


def _validated_aliases(characters: Sequence[LLMCharacter], text: str
                       ) -> tuple[list[LLMCharacter], list[str]]:
    """Keep only proven aliases; strong unproven proper names are promoted instead."""
    body = _body_text(text)
    shared: dict[str, set[str]] = {}
    for character in characters:
        for alias in character.aliases:
            shared.setdefault(_name_key(alias), set()).add(character.name)
    out: list[LLMCharacter] = []
    promotable: list[str] = []
    for character in characters:
        supported = [character.name]
        pending = [str(alias).strip() for alias in character.aliases if str(alias).strip()]
        kept: list[str] = []
        changed = True
        while changed:
            changed = False
            for alias in list(pending):
                if alias.casefold() in {name.casefold() for name in supported + kept}:
                    pending.remove(alias)
                    continue
                if len(shared.get(_name_key(alias), ())) > 1:
                    pending.remove(alias)
                    continue
                ok, why = _alias_supported(alias, supported, character.evidence, body)
                if ok:
                    kept.append(alias)
                    supported.append(alias)
                    pending.remove(alias)
                    changed = True
        for alias in pending:
            stats = _name_stats(alias, body)
            if (stats["total"] >= 3 and stats["mid"] >= 2
                    and not _place_like(alias, body)
                    and _name_like(alias, body, strict_descriptor=True)[0]):
                promotable.append(alias)
            else:
                log.info("cast alias %s: dropped %r", character.name, alias)
        out.append(LLMCharacter(
            name=character.name, role=character.role, description=character.description,
            aliases=kept, evidence=character.evidence, persona=character.persona,
            confidence=character.confidence, verified_by=character.verified_by,
            candidate_name=character.candidate_name))
    return out, promotable


def _promote_names(characters: Sequence[LLMCharacter], names: Sequence[str], text: str
                   ) -> list[LLMCharacter]:
    """Recreate rows for proper names that were absorbed as unproven aliases."""
    represented: set[str] = set()
    for character in characters:
        represented.add(_name_key(character.name))
        represented.update(_name_key(alias) for alias in character.aliases)
    out = list(characters)
    for name in _unique_names(names):
        key = _name_key(name)
        if not key or key in represented or name.casefold() in NEVER_CHARACTERS:
            continue
        stats = _name_stats(name, _body_text(text))
        if stats["total"] < 3 or stats["mid"] < 2:
            continue
        represented.add(key)
        out.append(LLMCharacter(
            name=name, role="character", aliases=[], evidence=[],
            persona=_persona_from({"gender_presentation": "unknown"}),
            confidence=0.5, verified_by="llm", candidate_name=name))
        log.info("cast: promoted unproven alias %r back to its own row", name)
    return out


def _strong_identity_links(characters: Sequence[LLMCharacter], text: str) -> list[dict]:
    """Find deterministic co-reference between two accepted rows.

    Only a pair that actually occurs near each other in the text is considered, and the
    surrounding source span must itself prove identity (full-name form or an explicit
    alias cue). Hypothetical/negated phrasing and family relations are refused by
    ``_pair_proof``.
    """
    haystack = _match_text(text)
    names = [character.name for character in characters]
    positions: dict[str, list[int]] = {}
    for name in names:
        pattern = _name_re(name)
        if pattern:
            positions[name] = [match.start() for match in pattern.finditer(haystack)]
    hints: list[dict] = []
    for left in range(len(names)):
        for right in range(left + 1, len(names)):
            a, b = names[left], names[right]
            xs, ys = positions.get(a) or [], positions.get(b) or []
            if not xs or not ys:
                continue
            closest = None
            ia = ib = 0
            while ia < len(xs) and ib < len(ys):
                distance = xs[ia] - ys[ib]
                if closest is None or abs(distance) < abs(closest[0]):
                    closest = (distance, xs[ia], ys[ib])
                if abs(distance) <= 120:
                    break
                if distance < 0:
                    ia += 1
                else:
                    ib += 1
            if closest is None or abs(closest[0]) > 120:
                continue
            _, x, y = closest
            low, high = min(x, y), max(x, y)
            quote = " ".join(haystack[max(0, low - 140):high + 180].split())
            proof = _pair_proof(a, b, quote)
            if proof:
                hints.append({"a": a, "b": b, "proof": proof, "quote": quote[:380]})
    return hints


def _apply_strong_links(characters: Sequence[LLMCharacter], text: str
                       ) -> list[LLMCharacter]:
    """Merge rows that the text itself proves are the same person."""
    rows = list(characters)
    region_text = " ".join(str(text or "").split()).casefold()
    for link in _strong_identity_links(rows, text)[:12]:
        ia = next((i for i, row in enumerate(rows)
                   if row.name.casefold() == link["a"].casefold()), None)
        ib = next((i for i, row in enumerate(rows)
                   if row.name.casefold() == link["b"].casefold()), None)
        if ia is None or ib is None or ia == ib:
            continue
        left, right = rows[ia], rows[ib]
        genders = []
        for row in (left, right):
            persona = row.persona or {}
            genders.append((str(persona.get("gender_presentation") or "unknown").lower(),
                            float(persona.get("gender_confidence") or 0.0)))
        known = {gender for gender, confidence in genders
                 if gender in {"f", "m"} and confidence >= 0.6}
        if len(known) > 1:
            log.info("cast strong link blocked by conflicting genders: %r + %r",
                     left.name, right.name)
            continue
        if not _same_region(left, right, region_text):
            log.info("cast strong link blocked by different regions: %r + %r",
                     left.name, right.name)
            continue
        merged = _merge_group([left, right])
        forms = list(dict.fromkeys([merged.name, *merged.aliases]))
        primary = max(forms, key=lambda form: (
            _name_stats(form, text)["total"], len(form.split()), form == merged.name))
        aliases = [form for form in forms if form.casefold() != primary.casefold()]
        rows[ia] = replace(merged, name=primary, aliases=aliases[:12])
        rows.pop(ib)
        log.info("cast strong identity link %r + %r (%s) -> %r",
                 left.name, right.name, link["proof"], primary)
    return rows


def _sample_windows(text: str, limit: int = 7000, windows: int = 5) -> str:
    """Spread the sample across the book instead of sending only its opening pages.

    A head-only sample is a known cast bias: characters who first appear late (or in a
    different story of a collection) are judged from someone else's scene.
    """
    text = str(text or "")
    if len(text) <= limit:
        return text
    window = max(600, limit // windows)
    chunks: list[str] = []
    for index in range(windows):
        fraction = 0.10 + 0.80 * (index / max(1, windows - 1))
        center = int(len(text) * fraction)
        start = max(0, min(len(text) - window, center - window // 2))
        if start and text[start:start + 1].strip():
            space = text.find(" ", start)
            if space >= 0:
                start = space + 1
        chunk = text[start:start + window].strip()
        if chunk and (not chunks or chunk not in chunks[-1]):
            chunks.append(chunk)
    return "\n\n[…]\n\n".join(chunks)


def _clean_aliases(name: str, aliases: Sequence[str], sample_text: str) -> list[str]:
    """Keep only alias strings that look like a name printed in this book.

    This is what stops "and", "with" or "naively" from becoming cast members (and from
    merging two unrelated characters through a shared common word).
    """
    out: list[str] = []
    seen = {_name_key(name)}
    for raw in aliases:
        alias = re.sub(r"\s+", " ", str(raw or "")).strip(" ,;:-")
        key = _name_key(alias)
        if (not key or key in seen or len(alias) > 80 or len(alias.split()) > 4
                or alias.casefold() in _ALIAS_STOPWORDS
                or not alias[:1].isupper()
                or not _word_in(sample_text, alias)):
            continue
        seen.add(key)
        out.append(alias)
    return out[:6]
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
                             for item in candidate.evidence[:_EVIDENCE_PER_CANDIDATE]
                             if not _front_matterish(item)],
                "context": [_clip(item, _CONTEXT_CHARS)
                            for item in candidate.context[:_CONTEXTS_PER_CANDIDATE]
                            if not _front_matterish(item)],
                "source": candidate.source,
            }
            for candidate in candidates
        ],
        "text_sample": _clip(_sample_windows(_body_text(sample_text), min(sample_chars, 7000), 5),
                             sample_chars),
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
    body = _body_text(sample_text)
    sample_norm = _norm(body)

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
        raw_aliases = _as_strings(entry.get("aliases")) or list(candidate.aliases)
        add(LLMCharacter(
            name=canonical,
            role=str(entry.get("role") or candidate.role or "character")[:80],
            description=str(entry.get("description"))[:300]
            if entry.get("description") else None,
            aliases=_clean_aliases(canonical, raw_aliases, body),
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
        aliases = _clean_aliases(name, _as_strings(entry.get("aliases")), body)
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


def _evidence_center(character: LLMCharacter, text: str) -> tuple[int, int] | None:
    """Median position and spread of a character's evidence quotes in the book."""
    positions: list[int] = []
    for quote in character.evidence[:10]:
        needle = " ".join(str(quote).split()).casefold()[:120]
        if len(needle) < 8:
            continue
        position = -1
        for probe in (needle, needle.rstrip(".,;:!? "), " ".join(needle.split()[:4])):
            if len(probe) < 8:
                continue
            position = text.find(probe)
            if position >= 0:
                break
        if position >= 0:
            positions.append(position)
    if not positions:
        return None
    positions.sort()
    return positions[len(positions) // 2], positions[-1] - positions[0]


def _same_region(left: LLMCharacter, right: LLMCharacter, text: str) -> bool:
    """Refuse a merge when both characters' evidence sits in different parts of the book.

    A collection can reuse a name across stories; merging on an alias alone would give
    two unrelated protagonists one voice. Characters whose evidence spans much of the
    book are treated as global and may still merge.
    """
    if not text.strip():
        return True
    a = _evidence_center(left, text)
    b = _evidence_center(right, text)
    if a is None or b is None:
        return True
    if max(a[1], b[1]) > len(text) * 0.3:
        return True
    return abs(a[0] - b[0]) <= max(30000, int(len(text) * 0.12))


def _merge_alias_clusters(characters: Sequence[LLMCharacter],
                          text: str = "") -> list[LLMCharacter]:
    """Union characters whose names or aliases refer to the same person."""
    characters = list(characters)
    if len(characters) < 2:
        return characters
    haystack = " ".join(text.split()).casefold() if text else ""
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
            if keys[left] & keys[right] and _same_region(
                    characters[left], characters[right], haystack):
                union(left, right)

    groups: dict[int, list[int]] = {}
    for index in range(len(characters)):
        groups.setdefault(find(index), []).append(index)
    return [_merge_group([characters[index] for index in group])
            for group in groups.values()]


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
    accepted, salvaged = _hygienic_characters(accepted, sample_text)
    accepted, promotable = _validated_aliases(accepted, sample_text)
    merged = _merge_alias_clusters(accepted, sample_text)
    merged = _apply_strong_links(merged, sample_text)
    merged = _promote_names(merged, [*salvaged, *promotable], sample_text)
    deduped: list[LLMCharacter] = []
    seen: set[str] = set()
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
