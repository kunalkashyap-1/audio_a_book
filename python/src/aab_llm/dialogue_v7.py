"""Production v7/Pi-fit dialogue attribution.

This is the production port of the evaluated ``proto_v7`` dialogue-only engine.  It
reconstructs quotation groups from the segment metadata written at ingest, builds a
chapter-scoped cast/prompt that fits a small context window, applies the deterministic
explicit-tag/POV/negative-evidence rules, and sends a small number of batched JSON-schema
requests.  Narration POV remains owned by ``aab_llm.narration``; callers pass the
authoritative POV name in.

Design rules kept from the prototype/evaluation:

* the complete production cast (canonical name, aliases, persona gender/role) is kept
  for deterministic lookup,
* prompts stay chapter-scoped (roster limited to POV, narration mentions, self-ID names
  and deterministic fallback characters),
* self-ID/bare-name candidates stay available but are never forced,
* explicit ``Unknown`` means the base voice (``character_id=None``); a missing or invalid
  answer stays unresolved at the deterministic ingest baseline, never defaulting to
  Unknown,
* no book-specific presence-signature table is used; scene cuts are only long (>2500
  character) quote gaps.
"""

from __future__ import annotations

import bisect
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Sequence

from aab_core import Paused

log = logging.getLogger("aab.llm.dialogue_v7")

PROMPT_VERSION = "dialogue-v7-1"
SCENE_GAP_CHARS = 2500

SYSTEM_PROMPT = (
    "You attribute quotation marks in novels to their exact speaker. "
    "Use narration speech tags, action beats, pronouns, addressee/vocative cues, "
    "POV/narrator, who is present, and conversational turn-taking. "
    "Consecutive dialogue lines usually alternate speakers; an untagged reply "
    "after a known speaker is usually a different present character, though one "
    "character can continue a multi-sentence turn across an interruption. "
    "A person merely addressed or mentioned inside a quotation is not its speaker "
    "unless narration explicitly tags them as the speaker. "
    "Choose \"Unknown\" only for an unnamed/unknown speaker (or someone not in the "
    "cast); never choose Unknown when a named cast member is clearly speaking. "
    "Resolved quotations marked [KNOWN Name] are context only. "
    "Follow the allowed choices for each target [Qn]. "
    "Return only the requested JSON object."
)

SPEECH_VERBS = (
    r"says?|said|asks?|asked|repl(?:y|ies|ied)|returns?|returned|retorts?|retorted|"
    r"cries?|cried|exclaims?|exclaimed|breathes?|breathed|whispers?|whispered|"
    r"murmurs?|murmured|mutters?|muttered|shouts?|shouted|yells?|yelled|snaps?|snapped|"
    r"spits?|spat|seethes?|seethed|declares?|declared|counters?|countered|"
    r"confesses?|confessed|questions?|questioned|complains?|complained|"
    r"mumbles?|mumbled|pleads?|pleaded|wails?|wailed|blubbers?|blubbered|"
    r"chirps?|chirped|finishes?|finished|adds?|added|continues?|continued|"
    r"observes?|observed|remarks?|remarked|suggests?|suggested|demands?|demanded|"
    r"insists?|insisted|barks?|barked|groans?|groaned|sighs?|sighed|laughs?|laughed|"
    r"reads?|read|recites?|recited|warns?|warned|hisses?|hissed|rasps?|rasped|"
    r"rushes?|rushed|"
    r"purrs?|purred|grunts?|grunted|spoke|speaks?|speak|surmises?|surmised|"
    r"taunts?|taunted|grinds?|ground|huffs?|huffed|snorts?|snorted|chuckles?|chuckled|"
    r"giggles?|giggled|teases?|teased|assures?|assured|admits?|admitted|agrees?|agreed|"
    r"argues?|argued|begs?|begged|offers?|offered|whines?|whined|squeaks?|squeaked|"
    r"stammers?|stammered|stutters?|stuttered|interrupts?|interrupted|announces?|announced|"
    r"calls?|called|responds?|responded|answers?|answered|explains?|explained|"
    r"informs?|informed|notes?|noted|repeats?|repeated|shrieks?|shrieked|squeals?|squealed|"
    r"scoffs?|scoffed|sneers?|sneered|snarls?|snarled|growls?|growled|coos?|cooed|"
    r"moans?|moaned|whimpers?|whimpered|sobs?|sobbed|screams?|screamed|roars?|roared|"
    r"bellows?|bellowed|drawls?|drawled|slurs?|slurred|croaks?|croaked|condemns?|condemned"
)
NAME_TOKEN = r"[A-Z][A-Za-z'’-]+"
TAG_NAME_BEFORE = re.compile(
    rf"\b({NAME_TOKEN}(?:\s+{NAME_TOKEN})?)\s+(?:{SPEECH_VERBS})\b")
TAG_NAME_AFTER = re.compile(
    rf"\b(?:{SPEECH_VERBS})\s+(?:to\s+)?({NAME_TOKEN}(?:\s+{NAME_TOKEN})?)\b")
TAG_PRONOUN = re.compile(rf"\b(I|he|she|they)\s+(?:{SPEECH_VERBS})\b")
ADDRESSEE_PATTERNS = [
    re.compile(rf"\b(?:said|asked|told|shouted|whispered|yelled|replied|spoke|says)\s+to\s+({NAME_TOKEN})\b"),
    re.compile(rf"\b(?:asked|told)\s+({NAME_TOKEN})\b"),
]
TAG_ANY_FIRST = re.compile(rf"(?<![A-Za-z])(I)\s+(?:{SPEECH_VERBS})\b")
TAG_ANY_THIRD = re.compile(rf"(?<![A-Za-z])(he|she|they)\s+(?:{SPEECH_VERBS})\b")
TAG_ANY_NAME_BEFORE = re.compile(
    rf"(?<![A-Za-z])({NAME_TOKEN}(?:\s+{NAME_TOKEN})?)\s+(?:{SPEECH_VERBS})\b")
TAG_ANY_NAME_AFTER = re.compile(
    rf"(?<![A-Za-z])(?:{SPEECH_VERBS})\s+(?!to\b)({NAME_TOKEN}(?:\s+{NAME_TOKEN})?)\b")
TAG_PRE_COMMA = re.compile(
    rf"({NAME_TOKEN}(?:\s+{NAME_TOKEN})?|I|he|she|they)\s+(?:{SPEECH_VERBS})\s*,\s*$")
_SPEECH_VERB_RE = re.compile(rf"\b(?:{SPEECH_VERBS})\b", re.I)
_SELF_ID_RE = re.compile(
    r"\b(?i:my name is|i am|i'm|call me)\s+"
    r"([A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+)?)")


def _normalize_gender(persona: Any) -> str | None:
    if not isinstance(persona, dict):
        return None
    raw = str(persona.get("gender_presentation") or persona.get("gender") or "")
    raw = raw.strip().casefold()
    if raw in {"m", "male", "man", "masculine", "boy"}:
        return "m"
    if raw in {"f", "female", "woman", "feminine", "girl"}:
        return "f"
    return None


@dataclass(frozen=True)
class CastMember:
    character_id: str | None
    name: str
    aliases: tuple[str, ...] = ()
    gender: str | None = None
    role: str | None = None

    def all_forms(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


class CastIndex:
    """Deterministic lookup over the complete production cast.

    Lookup is case-insensitive for model answers/tags; mention scanning uses a dynamic
    longest-first regex matching the prototype's case-sensitive capitalised name scan.
    """

    def __init__(self, members: Sequence[CastMember]):
        self.members: list[CastMember] = list(members)
        self._by_casefold: dict[str, CastMember] = {}
        self._alias_forms: list[tuple[str, str]] = []
        alias_to_name: dict[str, str] = {}
        for member in self.members:
            self._by_casefold.setdefault(member.name.casefold(), member)
            for alias in member.aliases:
                self._by_casefold.setdefault(alias.casefold(), member)
                alias_to_name.setdefault(alias, member.name)
            alias_to_name.setdefault(member.name, member.name)
        for form in sorted(alias_to_name, key=lambda value: (-len(value), value)):
            self._alias_forms.append((form, alias_to_name[form]))
        self._aliases_longest = sorted(
            [(alias, member.name) for member in self.members
             for alias in member.aliases],
            key=lambda item: (-len(item[0]), item[0]))
        self._mention_re = None
        self._mention_map: dict[str, str] = {}
        if self._alias_forms:
            # Longest first so a full name wins over a shorter head/surname alias.
            alternatives = "|".join(re.escape(form) for form, _ in self._alias_forms)
            self._mention_re = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")
            self._mention_map = {form: name for form, name in self._alias_forms}

    def resolve_name(self, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip().strip("\"'\u201c\u201d")
        if not text:
            return None
        if text.casefold() == "unknown":
            return "Unknown"
        member = self._by_casefold.get(text.casefold())
        return member.name if member is not None else None

    def member(self, name: Any) -> CastMember | None:
        if not name:
            return None
        if str(name).strip().casefold() == "unknown":
            return None
        return self._by_casefold.get(str(name).strip().casefold())

    def character_id(self, name: Any) -> str | None:
        member = self.member(name)
        return member.character_id if member is not None else None

    def gender(self, name: Any) -> str | None:
        member = self.member(name)
        return member.gender if member is not None else None

    def map_captured(self, value: Any) -> str | None:
        """Map a regex-captured proper name (possibly with an extra token)."""
        if not value:
            return None
        text = " ".join(str(value).split())
        if not text:
            return None
        resolved = self.resolve_name(text)
        if resolved and resolved != "Unknown":
            return resolved
        low = text.casefold()
        for alias, canonical in self._aliases_longest:
            if len(alias.split()) > 1 and low.startswith(alias.casefold() + " "):
                return canonical
        return None

    def find_mentions(self, text: str) -> list[tuple[int, int, str]]:
        if not self._mention_re or not text:
            return []
        taken = [False] * len(text)
        out: list[tuple[int, int, str]] = []
        for match in self._mention_re.finditer(text):
            if any(taken[match.start():match.end()]):
                continue
            if not match.group(0)[:1].isupper():
                continue
            for index in range(match.start(), match.end()):
                taken[index] = True
            out.append((match.start(), match.end(),
                        self._mention_map[match.group(0)]))
        return sorted(out)

    def names_in(self, text: str) -> set[str]:
        return {name for _start, _end, name in self.find_mentions(text)}


def build_cast_index(characters: Sequence[Any] | CastIndex) -> CastIndex:
    if isinstance(characters, CastIndex):
        return characters
    merged: dict[str, CastMember] = {}
    for row in characters or []:
        if isinstance(row, CastMember):
            member = row
        else:
            name = str(row.get("canonical_name") or row.get("name") or "").strip()
            if not name:
                continue
            aliases = tuple(dict.fromkeys(
                str(alias).strip() for alias in (row.get("aliases") or [])
                if str(alias).strip() and str(alias).strip().casefold() != name.casefold()))
            persona = row.get("persona")
            if not isinstance(persona, dict):
                persona = {}
            member = CastMember(
                character_id=row.get("id") or row.get("character_id"),
                name=name,
                aliases=aliases,
                gender=_normalize_gender(persona),
                role=str(row.get("role") or persona.get("role") or "").strip() or None,
            )
        key = member.name.casefold()
        if key in merged:
            previous = merged[key]
            aliases = tuple(dict.fromkeys((*previous.aliases, *member.aliases)))
            merged[key] = CastMember(
                character_id=previous.character_id or member.character_id,
                name=previous.name,
                aliases=aliases,
                gender=previous.gender or member.gender,
                role=previous.role or member.role,
            )
        else:
            merged[key] = member
    return CastIndex(list(merged.values()))


def cast_block(cast: CastIndex, names: Sequence[str], compact: bool = True) -> str:
    rows = []
    for name in names:
        if name == "Unknown":
            rows.append("Unknown" if compact else "Unknown (unnamed/unknown speaker)")
            continue
        member = cast.member(name)
        if member is None:
            rows.append(name)
            continue
        gender = member.gender or "unknown"
        aliases = [alias for alias in member.aliases
                   if alias.casefold() != member.name.casefold()]
        if compact:
            extra = f"; called {', '.join(aliases)}" if aliases else ""
            rows.append(f"{member.name} ({gender}{extra})")
        else:
            extra = f"; called {', '.join(aliases)}" if aliases else ""
            rows.append(f"{member.name} ({gender}{extra})")
    return "; ".join(rows)


# ---------------------------------------------------------------- reconstruction

@dataclass
class QuoteGroup:
    quote_index: int
    source_unit_ordinal: int | None
    paragraph_ordinal: int | None
    paragraph_key: Any
    segment_ids: list[str]
    text: str
    protected: bool
    fallback_character_id: str | None
    current_character_id: str | None = None
    start: int | None = None
    end: int | None = None
    in_prompt: bool = False
    prompt_index: int | None = None


@dataclass
class ChapterPlan:
    text: str
    groups: list[QuoteGroup]
    quotes: list[dict]
    meta: list[dict]
    scene_cuts: list[int]
    quote_scene: list[int]
    cast: CastIndex
    pov: str | None
    chapter_cast: list[str]
    roster: list[str]
    self_id_cast: list[str]
    narration_text: str


def _clean_narration(value: str) -> str:
    return re.sub(r"[\u201c\u201d\"]", " ", value)


def _build_blocks(segments: Sequence[dict],
                  protected_ids: set[str]) -> list[dict]:
    blocks: list[dict] = []
    for segment in segments:
        kind = str(segment.get("kind") or "")
        segment_id = str(segment.get("id") or "")
        unit = segment.get("source_unit_ordinal")
        key = ("unit", unit) if unit is not None else ("segment", segment_id)
        if blocks and blocks[-1]["key"] == key:
            block = blocks[-1]
        else:
            paragraph_ordinal = segment.get("paragraph_ordinal")
            paragraph_key = (("paragraph", paragraph_ordinal)
                             if paragraph_ordinal is not None
                             else ("unit", unit) if unit is not None
                             else ("segment", segment_id))
            block = {
                "key": key,
                "kind": kind,
                "source_unit_ordinal": unit,
                "paragraph_ordinal": paragraph_ordinal,
                "paragraph_key": paragraph_key,
                "segment_ids": [],
                "chunks": [],
                "fallback_character_id": None,
                "current_character_id": None,
                "protected": False,
            }
            blocks.append(block)
        if segment_id:
            block["segment_ids"].append(segment_id)
        text = str(segment.get("text") or "").strip()
        if text:
            block["chunks"].append(text)
        if block["fallback_character_id"] is None:
            block["fallback_character_id"] = segment.get("fallback_character_id")
        if block["current_character_id"] is None:
            block["current_character_id"] = segment.get("character_id")
        if (segment_id in protected_ids
                or str(segment.get("attribution_source") or "") == "manual"):
            block["protected"] = True
    for block in blocks:
        block["text"] = " ".join(block["chunks"]).strip()
    return blocks


def _find_scene_cuts(text: str, quotes: Sequence[dict],
                     gap_threshold: int = SCENE_GAP_CHARS) -> list[int]:
    cuts = []
    for index in range(len(quotes) - 1):
        gap = quotes[index + 1]["start"] - quotes[index]["end"]
        if gap > gap_threshold:
            cuts.append((quotes[index]["end"] + quotes[index + 1]["start"]) // 2)
    return sorted(cuts)


def narration_only(text: str, quotes: Sequence[dict]) -> str:
    """Chapter text with quotation bodies blanked out (same string offsets)."""
    chars = list(text)
    for quote in quotes:
        for index in range(max(0, quote["start"]),
                           min(len(chars), quote["end"])):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)


# ---------------------------------------------------------------- deterministic rules

def self_id_candidates(qtext: str, cast: CastIndex) -> set[str]:
    txt = " ".join(str(qtext or "").split()).strip()
    found: set[str] = set()
    bare = txt.strip(" .,!?;:…\"'\u201c\u201d")
    if bare:
        name = cast.resolve_name(bare)
        if name and name != "Unknown":
            found.add(name)
    for match in _SELF_ID_RE.finditer(txt):
        name = cast.map_captured(match.group(1).strip())
        if name:
            found.add(name)
    return found


def _after_tags(segment: str, pov: str | None, cast: CastIndex) -> list[tuple[int, str, str]]:
    first = re.split(r"(?<=[.!?])\s+", segment.strip())[0] if segment.strip() else ""
    seg = first[:180]
    found: list[tuple[int, str, str]] = []
    for match in TAG_ANY_NAME_BEFORE.finditer(seg):
        name = cast.map_captured(match.group(1).strip())
        if name:
            found.append((match.start(), "name", name))
    for match in TAG_ANY_NAME_AFTER.finditer(seg):
        name = cast.map_captured(match.group(1).strip())
        if name:
            found.append((match.start(), "name", name))
    for match in TAG_ANY_FIRST.finditer(seg):
        found.append((match.start(), "pov" if pov else "first", match.group(1)))
    for match in TAG_ANY_THIRD.finditer(seg):
        pron = match.group(1).lower()
        gtype = {"he": "third_male", "she": "third_female",
                 "they": "third_other"}[pron]
        found.append((match.start(), gtype, pron))
    found.sort(key=lambda item: (item[0], 0 if item[1] == "name" else 1))
    return found


def _pre_tags(segment: str, pov: str | None,
              cast: CastIndex) -> tuple[str, str] | None:
    tail = segment[-100:]
    match = TAG_PRE_COMMA.search(tail)
    if not match:
        return None
    raw = match.group(1).strip()
    if raw == "I":
        return ("pov" if pov else "first", raw)
    if raw.lower() in ("he", "she", "they"):
        return ({"he": "third_male", "she": "third_female",
                 "they": "third_other"}[raw.lower()], raw)
    name = cast.map_captured(raw)
    if name:
        return ("name", name)
    return None


def explicit_speaker(text: str, quote: dict, prev_end: int, next_start: int,
                     pov: str | None, cast: CastIndex) -> set[str]:
    before = _clean_narration(text[prev_end:quote["start"]])
    after = _clean_narration(text[quote["end"]:next_start])
    found: set[str] = set()
    for _pos, typ, value in _after_tags(after, pov, cast):
        if typ == "name":
            found.add(value)
        elif typ == "pov" and pov:
            found.add(pov)
    pre = _pre_tags(before, pov, cast)
    if pre:
        typ, value = pre
        if typ == "name":
            found.add(value)
        elif typ == "pov" and pov:
            found.add(pov)
    return found


def attribution_cue(text: str, quote: dict, prev_end: int, next_start: int,
                    pov: str | None, cast: CastIndex) -> dict:
    before = _clean_narration(text[prev_end:quote["start"]])
    after = _clean_narration(text[quote["end"]:next_start])
    after_tags = _after_tags(after, pov, cast)
    snippet = " ".join(after[:110].split())
    if after_tags:
        typ, value = after_tags[0][1], after_tags[0][2]
        return {"type": typ, "value": value, "snippet": snippet,
                "source": "after_tag"}
    first_after = (re.split(r"(?<=[.!?])\s+", after.strip())[0]
                   if after.strip() else "")
    match = re.search(r"\b(her|his|their)\s+voice\b", first_after[:180], re.I)
    if match:
        typ = {"her": "third_female", "his": "third_male",
               "their": "third_other"}[match.group(1).lower()]
        return {"type": typ, "value": match.group(1).lower(),
                "snippet": snippet, "source": "voice"}
    pre = _pre_tags(before, pov, cast)
    if pre:
        typ, value = pre
        return {"type": typ, "value": value, "snippet": snippet,
                "source": "pre_tag"}
    last = (re.split(r"(?<=[.!?])\s+", before.strip())[-1]
            if before.strip() else "")
    match = re.match(r"(She|He)\b", last)
    if (match and len(last) <= 180
            and not re.search(r"(?<![A-Za-z])I\b", last)
            and not _SPEECH_VERB_RE.search(last)):
        word = match.group(1).lower()
        typ = "third_female" if word == "she" else "third_male"
        return {"type": typ, "value": word,
                "snippet": " ".join(last.split())[:110],
                "source": "action_beat"}
    return {"type": None, "value": None, "snippet": snippet, "source": None}


def banned_for_line(text: str, quote: dict, prev_end: int, next_start: int,
                    pov: str | None, cast: CastIndex, *,
                    use_self_id: bool = False) -> tuple[set[str], set[str]]:
    banned = set(cast.names_in(quote["text"]))
    before = _clean_narration(text[prev_end:quote["start"]])
    after = _clean_narration(text[quote["end"]:next_start])
    for segment in (before[-180:], after[:180]):
        for pattern in ADDRESSEE_PATTERNS:
            for match in pattern.finditer(segment):
                name = cast.map_captured(match.group(1).strip())
                if name:
                    banned.add(name)
    explicit = explicit_speaker(text, quote, prev_end, next_start, pov, cast)
    self_ids: set[str] = set()
    if use_self_id:
        self_ids = self_id_candidates(quote["text"], cast)
    override = explicit | self_ids
    return banned - override, override


def allowed_choices_for_quote(meta: dict, roster: Sequence[str], pov: str | None,
                              cast: CastIndex) -> list[str]:
    """Broad deterministic candidate set, always including Unknown."""
    base = [name for name in roster if name != "Unknown"]
    banned = set(meta.get("banned") or [])
    base = [name for name in base if name not in banned]
    cue = meta.get("cue") or {}
    if cue.get("type") in ("third_male", "third_female"):
        want = "m" if cue["type"] == "third_male" else "f"
        keep = {
            name for name in base
            if name not in ("Unknown", pov)
            and (cast.gender(name) in (None, want))
        }
        keep |= set(meta.get("self_ids") or [])
        base = [name for name in base if name in keep or name == "Unknown"]
    if "Unknown" not in base:
        base.append("Unknown")
    if len(base) == 1:
        if pov and pov not in base:
            base.insert(0, pov)
        elif roster:
            for name in roster:
                if name not in base:
                    base.insert(0, name)
                    break
    return list(dict.fromkeys(base))


def make_batches(plan: ChapterPlan, k: int, max_span: int) -> list[list[int]]:
    quotes = plan.quotes
    meta = plan.meta
    scenes = plan.quote_scene
    batches: list[list[int]] = []
    cur: list[int] = []
    cur_scene = None
    for qi in range(len(quotes)):
        if meta[qi]["forced"]:
            continue
        scene = scenes[qi] if qi < len(scenes) else 0
        if cur:
            span = quotes[qi]["end"] - quotes[cur[0]]["start"]
            if len(cur) >= k or scene != cur_scene or span > max_span:
                batches.append(cur)
                cur = []
        cur.append(qi)
        cur_scene = scene
    if cur:
        batches.append(cur)
    return batches


# ---------------------------------------------------------------- plan and prompt

def build_chapter_plan(segments: Sequence[dict],
                       characters: Sequence[Any] | CastIndex, *,
                       protected: set[str] | None = None,
                       pov_name: str | None = None,
                       chapter: dict | None = None) -> ChapterPlan:
    """Reconstruct quote groups/pseudo-text and deterministic metadata (no model calls)."""
    del chapter  # title/label are carried by the caller/cache; prompt is cast/POV scoped
    cast = build_cast_index(characters)
    protected_ids = set(protected or set())
    blocks = _build_blocks(segments, protected_ids)
    groups: list[QuoteGroup] = []
    pseudo_parts: list[str] = []
    pseudo_len = 0
    last_paragraph_key: Any = None
    has_output = False

    def _append_separator(paragraph_key: Any) -> None:
        nonlocal pseudo_len, last_paragraph_key, has_output
        if not has_output:
            return
        separator = "\n\n" if paragraph_key != last_paragraph_key else " "
        pseudo_parts.append(separator)
        pseudo_len += len(separator)

    for block in blocks:
        kind = block["kind"]
        if kind == "heading":
            continue
        text = block["text"]
        if kind == "dialogue":
            quote_index = len(groups)
            group = QuoteGroup(
                quote_index=quote_index,
                source_unit_ordinal=block["source_unit_ordinal"],
                paragraph_ordinal=block["paragraph_ordinal"],
                paragraph_key=block["paragraph_key"],
                segment_ids=list(block["segment_ids"]),
                text=text,
                protected=bool(block["protected"]),
                fallback_character_id=block["fallback_character_id"],
                current_character_id=block["current_character_id"],
            )
            groups.append(group)
            if group.protected or not text.strip():
                continue
            _append_separator(block["paragraph_key"])
            pseudo_parts.append("\u201c")
            pseudo_len += 1
            group.start = pseudo_len
            pseudo_parts.append(text)
            pseudo_len += len(text)
            group.end = pseudo_len
            pseudo_parts.append("\u201d")
            pseudo_len += 1
            group.in_prompt = True
            last_paragraph_key = block["paragraph_key"]
            has_output = True
        elif kind == "narration":
            if not text.strip():
                continue
            _append_separator(block["paragraph_key"])
            pseudo_parts.append(text)
            pseudo_len += len(text)
            last_paragraph_key = block["paragraph_key"]
            has_output = True

    text = "".join(pseudo_parts)
    quotes: list[dict] = []
    for group in groups:
        if not group.in_prompt:
            continue
        group.prompt_index = len(quotes)
        quotes.append({
            "index": group.quote_index,
            "group": group,
            "text": group.text,
            "start": group.start,
            "end": group.end,
            "paragraph": group.paragraph_ordinal,
        })

    pov = str(pov_name or "").strip() or None
    self_id_cast: set[str] = set()
    for quote in quotes:
        self_id_cast |= self_id_candidates(quote["text"], cast)
    narration_text = narration_only(text, quotes)
    mention_counts = Counter(name for _s, _e, name
                             in cast.find_mentions(narration_text))
    chapter_cast: list[str] = [pov] if pov else []
    for name, _count in mention_counts.most_common():
        if name not in chapter_cast:
            chapter_cast.append(name)
    for name in sorted(self_id_cast):
        if name not in chapter_cast:
            chapter_cast.append(name)
    roster = list(chapter_cast)
    for group in groups:
        if group.protected or not group.in_prompt:
            continue
        fallback_name = None
        if group.fallback_character_id:
            fallback_name = next(
                (member.name for member in cast.members
                 if member.character_id == group.fallback_character_id), None)
        if fallback_name and fallback_name not in roster:
            roster.append(fallback_name)

    meta: list[dict] = []
    for qi, quote in enumerate(quotes):
        prev_end = (quotes[qi - 1]["end"] if qi > 0
                    else max(0, quote["start"] - 400))
        next_start = (quotes[qi + 1]["start"] if qi + 1 < len(quotes)
                      else min(len(text), quote["end"] + 400))
        self_ids = self_id_candidates(quote["text"], cast)
        cue = attribution_cue(text, quote, prev_end, next_start, pov, cast)
        banned, override = banned_for_line(text, quote, prev_end, next_start,
                                           pov, cast, use_self_id=False)
        # Self-ID/bare-name candidates override only the negative-evidence ban; they
        # are not forced deterministic answers.
        banned = set(banned) - set(self_ids)
        forced = False
        forced_name = None
        forced_reason = None
        if cue.get("type") == "name":
            target = cue.get("value")
            if target and cast.member(target) is not None:
                forced = True
                forced_name = target
                forced_reason = "name_tag"
        elif cue.get("type") == "pov" and pov and cast.member(pov) is not None:
            forced = True
            forced_name = pov
            forced_reason = "pov_tag"
        meta.append({
            "self_ids": sorted(self_ids),
            "cue": cue,
            "banned": sorted(banned),
            "explicit": sorted(override),
            "forced": forced,
            "forced_name": forced_name,
            "forced_reason": forced_reason,
            "options": [],
        })

    for qi, item in enumerate(meta):
        if item["forced"]:
            item["options"] = [item["forced_name"]]
        else:
            item["options"] = allowed_choices_for_quote(
                item, roster, pov, cast)

    cuts = _find_scene_cuts(text, quotes)
    quote_scene = [bisect.bisect_right(cuts, quote["start"]) for quote in quotes]
    return ChapterPlan(
        text=text, groups=groups, quotes=quotes, meta=meta,
        scene_cuts=cuts, quote_scene=quote_scene, cast=cast, pov=pov,
        chapter_cast=chapter_cast, roster=roster,
        self_id_cast=sorted(self_id_cast), narration_text=narration_text)


def render_marked_passage(text: str, quotes: Sequence[dict],
                          target_qis: Sequence[int], meta: Sequence[dict],
                          margin: int, merge_gap: int = 30) -> str:
    target_map = {qi: f"Q{j}" for j, qi in enumerate(target_qis, start=1)}
    forced_map = {index: item["forced_name"] for index, item in enumerate(meta)
                  if item.get("forced") and item.get("forced_name")}
    intervals: list[tuple[int, int]] = []
    for qi in target_qis:
        quote = quotes[qi]
        lo = max(0, quote["start"] - margin)
        hi = min(len(text), quote["end"] + margin)
        if intervals and lo <= intervals[-1][1] + merge_gap:
            intervals[-1] = (intervals[-1][0], max(intervals[-1][1], hi))
        else:
            intervals.append((lo, hi))
    windows = []
    for lo, hi in intervals:
        inside = [index for index, quote in enumerate(quotes)
                  if quote["start"] >= lo and quote["end"] <= hi]
        parts = []
        pos = lo
        for index in sorted(inside, key=lambda item: quotes[item]["start"]):
            quote = quotes[index]
            marker_pos = (quote["start"] - 1
                          if quote["start"] > lo
                          and text[quote["start"] - 1] in "\u201c\"\u201d"
                          else quote["start"])
            if marker_pos < pos:
                marker_pos = pos
            parts.append(text[pos:marker_pos])
            if index in target_map:
                parts.append(f"[{target_map[index]}] ")
            elif index in forced_map:
                parts.append(f"[KNOWN {forced_map[index]}] ")
            pos = marker_pos
        parts.append(text[pos:hi])
        windows.append("".join(parts))
    return "\n...\n".join(windows)


def build_messages(plan: ChapterPlan, batch_qis: Sequence[int],
                   margin: int) -> tuple[list[dict], dict[str, list[str]], str]:
    choices_by_id = {
        f"Q{j}": list(plan.meta[qi]["options"])
        for j, qi in enumerate(batch_qis, start=1)
    }
    passage = render_marked_passage(plan.text, plan.quotes, list(batch_qis),
                                    plan.meta, margin=margin)
    header = []
    if plan.pov:
        header.append(
            f"POV/NARRATOR: {plan.pov}. In narration outside quotation marks, first-person "
            f"\"I/me/my\" is {plan.pov}; a quotation tagged \"I [speech verb]\" is spoken by {plan.pov}. "
            f"Inside quotation marks, \"I/me/my\" refers to that quotation's speaker "
            f"(determine the speaker from tags/turns; it need not be {plan.pov}). "
            f"A quotation tagged \"he/she/they [speech verb]\" is spoken by another "
            f"character, not {plan.pov}; if that character is unnamed/not in the cast, "
            f"choose Unknown.")
    else:
        header.append("POV/NARRATOR: unknown.")
    roster = plan.roster or plan.chapter_cast
    header.append("CHAPTER CAST: " + cast_block(plan.cast, roster, compact=True)
                  + "; Unknown (unnamed/unknown speaker)")
    lines = [
        "\n".join(header),
        "",
        f"PASSAGE (target quotations marked [Q1]..[Q{len(batch_qis)}]; "
        "[KNOWN Name] marks context quotations already resolved):",
        passage,
        "",
        "TASK: For each target quotation in the passage, choose its speaker from the "
        "allowed choices. A person addressed or mentioned inside a quotation is not "
        "its speaker unless a narration tag explicitly says so.",
        "ALLOWED CHOICES:",
    ]
    for j in range(1, len(batch_qis) + 1):
        qid = f"Q{j}"
        lines.append(f"{qid}: " + " | ".join(choices_by_id[qid]))
    lines.append('Return only a JSON object mapping each Q id to one exact allowed '
                 'speaker name, e.g. {"Q1":"Name","Q2":"Unknown"}.')
    user = "\n".join(lines)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]
    return messages, choices_by_id, passage


def build_schema(choices_by_id: dict[str, list[str]]) -> dict:
    props = {
        qid: {"type": "string", "enum": opts}
        for qid, opts in choices_by_id.items()
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(choices_by_id.keys()),
        "additionalProperties": False,
    }


# ---------------------------------------------------------------- parsing and execution

def _strip_reasoning_and_fences(content: str) -> str:
    text = (content or "").strip()
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text,
                  flags=re.IGNORECASE | re.DOTALL).strip()
    text = re.sub(r"</?think(?:ing)?>", "", text, flags=re.IGNORECASE).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_payload(content: Any) -> dict:
    """Tolerantly turn a model reply (dict or text) into an object."""
    if isinstance(content, dict):
        return content
    if isinstance(content, list):
        return {}
    text = _strip_reasoning_and_fences(str(content or ""))
    obj = None
    try:
        obj = json.loads(text)
    except Exception:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                obj = json.loads(match.group(0))
            except Exception:
                obj = None
    if isinstance(obj, dict):
        return obj
    obj = {}
    for qid, value in re.findall(r'"(Q\d+)"\s*:\s*"([^"]+)"', text):
        obj[qid] = value
    return obj


def parse_answers(content: Any, choices_by_id: dict[str, list[str]],
                  cast: CastIndex) -> tuple[dict[str, str], list[str],
                                            dict[str, Any]]:
    """Validate answers against allowed choices.

    Returns ``(accepted, invalid, raw_values)``.  A canonical ``Unknown`` is accepted
    only when it is in the allowed choices; invalid/missing values are omitted from
    ``accepted`` so callers leave the deterministic baseline in place.
    """
    obj = parse_payload(content)
    out: dict[str, str] = {}
    invalid: list[str] = []
    raw_values: dict[str, Any] = {}
    for qid, opts in choices_by_id.items():
        found = None
        present = False
        for key, value in obj.items():
            if str(key).strip().lower() == qid.lower():
                found = value
                present = True
                break
        raw_values[qid] = found
        canon = cast.resolve_name(found) if present else None
        if canon is not None and canon in opts:
            out[qid] = canon
        else:
            invalid.append(f"{qid}={found!r}" if present else f"{qid}=<missing>")
    return out, invalid, raw_values


@dataclass
class Outcome:
    status: str = "failed"
    assignments: dict[str, str | None] = field(default_factory=dict)
    proposals: list[dict] = field(default_factory=list)
    groups_total: int = 0
    groups_answered: int = 0
    batches: int = 0
    invalid: list[str] = field(default_factory=list)
    error: str | None = None
    plan: ChapterPlan | None = None


def _proposal_base(group: QuoteGroup) -> dict:
    return {
        "quote_index": group.quote_index,
        "source_unit_ordinal": group.source_unit_ordinal,
        "paragraph_ordinal": group.paragraph_ordinal,
        "segment_ids": list(group.segment_ids),
        "text": group.text,
        "proposed_name": None,
        "proposed_character_id": None,
        "fallback_character_id": group.fallback_character_id,
        "status": "unresolved",
        "forced_reason": None,
        "cue": None,
        "options": None,
        "raw_answer": None,
    }


def run_chapter(*, client, segments: Sequence[dict],
                characters: Sequence[Any] | CastIndex,
                chapter: dict | None = None,
                protected: set[str] | None = None,
                pov_name: str | None = None,
                batch: int = 12, margin: int = 220, max_span: int = 4000,
                num_ctx: int = 2048, num_thread: int = 4,
                think: bool = False, temperature: float = 0.0,
                seed: int = 42, format_mode: str = "schema",
                max_calls: int = 40) -> Outcome:
    """Run deterministic v7 rules plus batched structured calls for one chapter.

    ``format_mode`` is ``schema``, ``json`` or ``prompt``; ``Unknown`` maps to the base
    voice, missing/invalid answers stay unresolved (baseline), and protected/manual
    groups never enter the prompt.
    """
    plan = build_chapter_plan(segments, characters, protected=protected,
                              pov_name=pov_name, chapter=chapter)
    proposals = [_proposal_base(group) for group in plan.groups]
    by_group = {item["quote_index"]: item for item in proposals}
    outcome = Outcome(proposals=proposals, groups_total=len(proposals),
                      plan=plan)
    if not plan.quotes:
        outcome.status = "skipped"
        outcome.error = "no assignable dialogue groups"
        for group in plan.groups:
            if group.protected:
                by_group[group.quote_index]["status"] = "manual"
        return outcome

    for group in plan.groups:
        if group.protected:
            by_group[group.quote_index]["status"] = "manual"

    # Deterministic forced assignments and initially unresolved proposals.
    answered = 0
    for qi, quote in enumerate(plan.quotes):
        group = quote["group"]
        meta = plan.meta[qi]
        proposal = by_group[group.quote_index]
        proposal["cue"] = meta["cue"]
        if meta["forced"]:
            name = meta["forced_name"]
            character_id = plan.cast.character_id(name)
            proposal["options"] = [name]
            proposal["forced_reason"] = meta["forced_reason"]
            if character_id is None:
                proposal["status"] = "unresolved"
                continue
            proposal["status"] = "forced"
            proposal["proposed_name"] = name
            proposal["proposed_character_id"] = character_id
            answered += 1
            for segment_id in group.segment_ids:
                outcome.assignments[segment_id] = character_id
        else:
            proposal["options"] = list(meta["options"])

    batches = make_batches(plan, k=int(batch), max_span=int(max_span))
    errors: list[str] = []
    attempted = 0
    for batch_qis in batches:
        if attempted >= max(0, int(max_calls)):
            break
        messages, choices_by_id, _passage = build_messages(
            plan, batch_qis, margin=int(margin))
        schema = build_schema(choices_by_id)
        options: dict[str, Any] = {
            "temperature": float(temperature),
            "seed": int(seed),
            "num_ctx": int(num_ctx),
            "num_predict": max(160, 24 * len(batch_qis) + 64),
        }
        if num_thread:
            options["num_thread"] = int(num_thread)
        attempted += 1
        try:
            reply = client.chat_structured(
                messages, schema=schema, format=format_mode,
                options=options, think=bool(think))
        except Paused:
            raise
        except Exception as exc:
            log.warning("dialogue v7 batch failed: %s", exc)
            errors.append(str(exc)[:200])
            continue
        accepted, invalid, raw_values = parse_answers(
            reply, choices_by_id, plan.cast)
        outcome.invalid.extend(invalid)
        for j, qi in enumerate(batch_qis, start=1):
            qid = f"Q{j}"
            quote = plan.quotes[qi]
            group = quote["group"]
            proposal = by_group[group.quote_index]
            raw_value = raw_values.get(qid)
            if qid in raw_values:
                proposal["raw_answer"] = json.dumps(
                    raw_value, ensure_ascii=False)
            name = accepted.get(qid)
            if name is None:
                continue
            if name == "Unknown":
                proposal["status"] = "unknown"
                proposal["proposed_name"] = "Unknown"
                proposal["proposed_character_id"] = None
                answered += 1
                for segment_id in group.segment_ids:
                    outcome.assignments[segment_id] = None
                continue
            character_id = plan.cast.character_id(name)
            if character_id is None:
                outcome.invalid.append(f"{qid}={name!r} has no character id")
                continue
            proposal["status"] = "resolved"
            proposal["proposed_name"] = name
            proposal["proposed_character_id"] = character_id
            answered += 1
            for segment_id in group.segment_ids:
                outcome.assignments[segment_id] = character_id

    outcome.groups_answered = answered
    outcome.batches = attempted
    prompt_total = len(plan.quotes)
    capped = attempted < len(batches)
    if answered == prompt_total:
        outcome.status = "complete"
    elif answered > 0 or capped:
        outcome.status = "partial"
    else:
        outcome.status = "failed"
        if not errors and not outcome.invalid:
            errors.append("no assignment accepted")
    if capped:
        errors.append(
            f"stopped at max_calls={int(max_calls)} after {attempted}/{len(batches)} batches")
    outcome.error = ("; ".join(errors)[:400] if errors else None)
    if outcome.status == "failed" and not outcome.error:
        outcome.error = (f"no assignment accepted ({len(outcome.invalid)} invalid)"
                         if outcome.invalid else "no assignment accepted")
    return outcome
