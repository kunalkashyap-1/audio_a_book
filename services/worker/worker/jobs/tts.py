"""Render a chapter: compute keys, reuse what exists, synthesise only what is missing."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
import aab_jobs
from aab_audio import (SAMPLE_RATE, build_master_with_report, duration_ms, silence,
                       write_wav)
from aab_ingest import (clean_ocr_texts, detect_document_language,
                        detect_segment_language)
from aab_llm import attribution
from aab_llm import context as llm_context
from aab_llm import dialogue_v7
from aab_llm import registry as llm_registry
from aab_llm.narration import (NARRATION_PROMPT_VERSION, ChapterVoice,
                               analyze_chapter_voice, label_consensus)
from aab_providers import UnsupportedLanguage, require_supported_languages
from aab_tts import (model_block, params_block, perf_block, render_key, speakable,
                     speaker_identity, voice_block)
from aab_tts.qc import QCResult, qc_part, qc_roundtrip
from aab_core import BudgetExceeded, Paused, ensure_media_bytes, sha256_hex

from .. import killswitch
from .common import get_provider
from .memory_handoff import MemoryHandoff, wrap_client

log = logging.getLogger("aab.tts")

BATCH_LINES = 16
POLICY_VERSION = "tts-0.2"


def _cast_client(engine: sa.Engine, settings):
    """The cast route doubles as the narration-attribution route."""
    if (settings.llm_provider or "").strip().lower() in {"none", "off"}:
        return None
    return llm_registry.client_for(engine, settings, "cast",
                                   guard=killswitch.guard(engine))


def _word_present(text: str, name: str) -> bool:
    haystack = re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold())
    needle = re.sub(r"[^a-z0-9]+", " ", str(name or "").casefold()).strip()
    if not needle:
        return False
    return re.search(
        rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def _scoped_cast(characters: list[dict], text: str, segments) -> list[dict]:
    """Only the characters that can plausibly speak in this chapter.

    A collection's cast is book-global; without this, a character from another story
    competes for every line. A character is kept when named in the chapter or already
    bound to one of its segments. If that leaves nobody, the full cast is kept.
    """
    if len(characters) <= 2:
        return characters
    assigned = {segment.get("character_id") for segment in segments
                if segment.get("character_id")}
    kept = [
        character for character in characters
        if character.get("id") in assigned
        or any(_word_present(text, name)
               for name in (character.get("canonical_name") or character.get("name"),
                            *(character.get("aliases") or [])) if name)
    ]
    return kept or characters


def _character_id_for(conn, work_id: str, name: str) -> str | None:
    key = name.casefold()
    for row in db.list_characters(conn, work_id):
        if row["canonical_name"].casefold() == key or any(
                alias.casefold() == key for alias in row.get("aliases") or []):
            return row["id"]
    return None


def _narration_context_chars(settings, context_tokens: int | None) -> int:
    """Prompt budget for the chapter voice pass, in characters.

    The model needs the scene, not a fixed head excerpt. Use the routed context when we
    have it; cap so a very large model does not receive the whole book by accident.
    """
    tokens = int(context_tokens or getattr(settings, "attribution_context_tokens", 4096))
    return min(60000, max(6000, int(tokens * 2.5)))


def _previous_pov(conn, chapter: dict, characters: list[dict]) -> str | None:
    ordinal = int(chapter.get("ordinal") or 0)
    if ordinal <= 0:
        return None
    chapters = db.list_chapters_for_revision(conn, chapter["revision_id"])
    previous = next((row for row in chapters
                     if int(row.get("ordinal") or 0) == ordinal - 1), None)
    if not previous:
        return None
    voice = db.get_chapter_narration_voice(conn, previous["id"])
    if (not voice or voice.get("state") not in {"bound", "manual"}
            or not voice.get("character_id")):
        return None
    return next((row["canonical_name"] for row in characters
                 if row["id"] == voice["character_id"]), None)


def _label_prior(engine: sa.Engine, chapter: dict, characters: list[dict]) -> str | None:
    """Consensus POV for this chapter's label from strict self-ties in sibling chapters.

    Deterministic and model-free: it never uses a stored (possibly wrong) narration
    decision, only explicit self-identification in the prose. A label with conflicting
    owners contributes nothing.
    """
    label = str(chapter.get("pov_label") or "").strip()
    if not label or len(characters) < 2:
        return None
    rows = []
    with engine.connect() as conn:
        revision_id = chapter.get("revision_id") or db.get_chapter(
            conn, chapter["id"]).get("revision_id")
        chapters = db.list_chapters_for_revision(conn, revision_id)
        siblings = [row for row in chapters
                    if str(row.get("pov_label") or "").strip().casefold()
                    == label.casefold()]
        for row in siblings[:20]:
            rows.append({
                "label": row.get("pov_label"),
                "lines": [{"kind": line["kind"], "text": line["text"]}
                          for line in db.chapter_lines(conn, row["id"])
                          if line["kind"] in {"narration", "dialogue"}],
            })
    return label_consensus(characters, rows).get(" ".join(label.split()).casefold())


def _narration_state(voice) -> str:
    if voice.bound:
        return "manual" if voice.verified_by == "manual" else "bound"
    if voice.mode in {"third_person", "dialogue_only", "mixed", "unclear"}:
        return voice.mode
    return "unresolved"


def _apply_narration_voice(engine: sa.Engine, settings, chapter: dict, voice, *,
                           character_id: str | None, content_hash: str,
                           cast_hash: str, route_stamp: str, shadow: bool) -> dict:
    """Write (or only describe, in shadow mode) the chapter's narrative voice.

    In shadow mode the proposed assignment is persisted with a ``shadow:`` state so an
    operator can review the diff, but ``narration_segments`` is untouched and a later
    auto run does not silently reuse it.
    """
    state = _narration_state(voice)
    transient = voice.verified_by == "error"
    bound_states = {"bound", "manual"}
    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
    proposed = {}
    bind = 0
    base = 0
    for segment in segments:
        if segment["kind"] != "narration":
            continue
        if segment.get("attribution_source") == "manual":
            proposed[segment["id"]] = segment.get("character_id")
            continue
        if state in bound_states and character_id:
            proposed[segment["id"]] = character_id
            bind += 1
        elif state in {"third_person", "dialogue_only", "mixed", "unclear",
                       "unresolved"}:
            # An unbound state must not keep a stale chapter-level binding from an
            # earlier pass. Per-line LLM/heuristic assignments are this chapter's own
            # work and are preserved; a transient model error keeps everything.
            source = str(segment.get("attribution_source") or "")
            if transient or source not in {"chapter_pov", "chapter_override",
                                          "chapter_voice"}:
                proposed[segment["id"]] = segment.get("character_id")
            else:
                proposed[segment["id"]] = None
                base += 1
        else:
            proposed[segment["id"]] = segment.get("character_id")

    decision = {
        "chapter_id": chapter["id"],
        "mode": voice.mode,
        "state": state,
        "character_id": character_id if state in bound_states else None,
        "character_name": voice.character_name,
        "confidence": float(voice.confidence or 0.0),
        "evidence": list(voice.evidence or []),
        "verified_by": voice.verified_by,
        "would_bind": bind,
        "would_base": base,
        "proposed": proposed,
    }
    if shadow:
        log.info(
            "narration shadow %s: mode=%s pov=%s state=%s confidence=%.2f "
            "would_bind=%d would_base=%d",
            chapter["id"], voice.mode, voice.character_name or "-", state,
            float(voice.confidence or 0.0), bind, base)
        with engine.begin() as conn:
            if not transient:
                db.save_chapter_narration_voice(
                    conn, chapter["id"], content_hash=content_hash, cast_hash=cast_hash,
                    prompt_version=NARRATION_PROMPT_VERSION, route_stamp=route_stamp,
                    mode=voice.mode,
                    character_id=character_id if state in bound_states else None,
                    confidence=float(voice.confidence or 0.0),
                    evidence=json.dumps(list(voice.evidence or [])),
                    state=f"shadow:{state}", error=state)
        return decision

    with engine.begin() as conn:
        if state in bound_states and character_id:
            db.assign_narration_speaker(
                conn, chapter["id"], character_id,
                source="chapter_override" if state == "manual" else "chapter_pov",
                only_unattributed=False, preserve_manual=True)
        elif (state in {"third_person", "dialogue_only", "mixed", "unclear",
                        "unresolved"} and not transient):
            stale = [segment["id"] for segment in segments
                     if segment["kind"] == "narration"
                     and str(segment.get("attribution_source") or "")
                     in {"chapter_pov", "chapter_override", "chapter_voice"}]
            if stale:
                db.apply_attribution(conn, chapter["id"], dict.fromkeys(stale),
                                     source="chapter_voice")
        if not transient:
            db.save_chapter_narration_voice(
                conn, chapter["id"], content_hash=content_hash, cast_hash=cast_hash,
                prompt_version=NARRATION_PROMPT_VERSION, route_stamp=route_stamp,
                mode=voice.mode,
                character_id=character_id if state in bound_states else None,
                confidence=float(voice.confidence or 0.0),
                evidence=json.dumps(list(voice.evidence or [])),
                state=state,
                error=None if state in {"bound", "manual", "third_person",
                                        "dialogue_only"} else state)
    log.info("narration %s: mode=%s voice=%s state=%s (%s)", chapter["id"],
             voice.mode, voice.character_name or "-", state, voice.verified_by)
    return decision


def _attribute_narration(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                         allow_llm: bool = True,
                         client=None, context_tokens: int | None = None,
                         route_stamp: str = "",
                         force_shadow: bool = False,
                         handoff=None) -> dict | None:
    """Resolve one chapter's narrative voice from context, then bind its prose.

    ``kind='narration'`` is structural: it means non-quoted prose, not "the narrator".
    In a first-person chapter that prose is the POV character's voice and inner monologue.
    The decision is cached per chapter so a cached dialogue pass cannot hide it and a
    re-render does not pay for the model again. ``shadow`` computes and logs the proposal
    without touching ``narration_segments``.
    """
    mode = "shadow" if force_shadow else getattr(settings, "llm_pov_attribution", "auto")
    if mode == "off":
        return None

    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
        narration = [segment for segment in segments if segment["kind"] == "narration"]
        if not narration:
            return None
        characters = db.list_characters(conn, work["id"])
        if not characters:
            return None
        content_hash = db.chapter_content_hash(conn, chapter["id"])
        cast_hash = db.cast_hash(characters)
        cached = db.get_chapter_narration_voice(conn, chapter["id"])
        override = db.get_narration_override(
            conn, work["id"], int(chapter.get("ordinal") or 0))
        previous_pov = _previous_pov(conn, chapter, characters)

    # 1. An operator override wins over both the cache and the model.
    if override:
        character_id = override["character_id"]
        name = next((row["canonical_name"] for row in characters
                     if row["id"] == character_id), None)
        voice = ChapterVoice("first_person", name, 1.0, ["operator override"], "manual")
        return _apply_narration_voice(
            engine, settings, chapter, voice, character_id=character_id,
            content_hash=content_hash, cast_hash=cast_hash, route_stamp=route_stamp,
            shadow=mode == "shadow")

    # 2. Reuse a decision computed for the same content, cast and route. Shadow rows are
    # reviewable but are never reused by auto mode; an operator override row is never
    # reused after the override itself is cleared.
    cached_state = str(cached.get("state") or "") if cached else ""
    is_shadow_row = cached_state.startswith("shadow:")
    if (cached and cached["content_hash"] == content_hash
            and cached["cast_hash"] == cast_hash
            and cached["prompt_version"] == NARRATION_PROMPT_VERSION
            and cached["route_stamp"] == route_stamp
            and cached_state not in {"manual", "shadow:manual",
                                     "unresolved", "unclear",
                                     "shadow:unresolved", "shadow:unclear"}
            and is_shadow_row == (mode == "shadow")):
        voice = ChapterVoice(
            cached.get("mode") or "unclear",
            next((row["canonical_name"] for row in characters
                  if row["id"] == cached.get("character_id")), None),
            float(cached.get("confidence") or 0.0),
            json.loads(cached.get("evidence") or "[]"),
            "cached")
        return _apply_narration_voice(
            engine, settings, chapter, voice, character_id=cached.get("character_id"),
            content_hash=content_hash, cast_hash=cast_hash, route_stamp=route_stamp,
            shadow=mode == "shadow")

    # 3. A chapter whose prose is already consistently bound to one voice by the
    # chapter-level pass needs no new call. Assignments that carry an operator's manual
    # decision or an old override are deliberately recomputed.
    bound_ids = {segment.get("character_id") for segment in narration}
    if (all(segment.get("character_id") for segment in narration)
            and len(bound_ids) == 1
            and all(segment.get("attribution_source") == "chapter_pov"
                    for segment in narration)):
        character_id = narration[0]["character_id"]
        name = next((row["canonical_name"] for row in characters
                     if row["id"] == character_id), None)
        voice = ChapterVoice("first_person", name, 1.0, ["existing assignment"],
                             "existing")
        return _apply_narration_voice(
            engine, settings, chapter, voice, character_id=character_id,
            content_hash=content_hash, cast_hash=cast_hash, route_stamp=route_stamp,
            shadow=mode == "shadow")

    # 4. Resolve from the chapter's own context.
    if allow_llm and client is None:
        try:
            client = _cast_client(engine, settings)
        except Exception as exc:  # pragma: no cover - defensive
            log.info("narration %s: no client (%s)", chapter["id"], exc)
            client = None
    client = wrap_client(client, handoff)
    lines = [{"kind": segment["kind"], "text": segment["text"]}
             for segment in segments if segment["kind"] in {"narration", "dialogue"}]
    voice = analyze_chapter_voice(
        lines, characters, client,
        pov_label=chapter.get("pov_label"), previous_pov=previous_pov,
        label_prior=_label_prior(engine, chapter, characters),
        context_chars=_narration_context_chars(settings, context_tokens))

    character_id = None
    if voice.character_name:
        with engine.connect() as conn:
            character_id = _character_id_for(conn, work["id"], voice.character_name)
    decision = _apply_narration_voice(
        engine, settings, chapter, voice, character_id=character_id,
        content_hash=content_hash, cast_hash=cast_hash, route_stamp=route_stamp,
        shadow=mode == "shadow")

    if mode == "required" and voice.verified_by == "error":
        raise RuntimeError(
            f"narration voice check failed for chapter {chapter['id']}; "
            "AAB_LLM_POV_ATTRIBUTION=required")
    if mode == "required" and voice.mode == "first_person" and not voice.bound:
        raise RuntimeError(
            f"narration voice unresolved for chapter {chapter['id']}; "
            "AAB_LLM_POV_ATTRIBUTION=required")
    return decision


def _attribution_route(engine: sa.Engine, settings) -> tuple[str, dict | None]:
    """Routing stamp plus the primary provider row, without probing the endpoint."""
    config = llm_registry.load(engine, settings)
    chain = config.chain("attribution")
    if not chain:
        return "", None
    row, model = chain[0]
    return f"{row.get('id')}|{model}|{row.get('updated_at')}", row


V7_CACHEABLE_STATUSES = frozenset({"complete", "partial", "skipped"})


def _dialogue_engine(settings, work: dict) -> str:
    """Resolve the dialogue engine and apply the per-work v7 allowlist."""
    requested = str(getattr(settings, "dialogue_attribution_engine", "legacy")
                    or "legacy").strip().lower()
    if requested not in {"v7", "v7-shadow"}:
        return "legacy"
    raw = str(getattr(settings, "dialogue_attribution_v7_work_ids", "") or "")
    allowed = {part.strip() for part in raw.split(",") if part.strip()}
    if allowed and str(work.get("id") or "") not in allowed:
        log.info("dialogue attribution %s: v7 allowlist excludes work %s; using legacy",
                 requested, work.get("id"))
        return "legacy"
    return requested


def _v7_options(settings) -> dict:
    """Effective v7 prompt/runtime options passed to ``dialogue_v7.run_chapter``."""
    return {
        "batch": int(getattr(settings, "dialogue_v7_batch", 12)),
        "margin": int(getattr(settings, "dialogue_v7_margin", 220)),
        "max_span": int(getattr(settings, "dialogue_v7_max_span", 4000)),
        "num_ctx": int(getattr(settings, "dialogue_v7_num_ctx", 2048)),
        "num_thread": int(getattr(settings, "dialogue_v7_num_thread", 4)),
        "think": bool(getattr(settings, "dialogue_v7_think", False)),
        "temperature": float(getattr(settings, "dialogue_v7_temperature", 0.0)),
        "seed": int(getattr(settings, "dialogue_v7_seed", 42)),
        "format_mode": str(getattr(settings, "dialogue_v7_format", "schema")
                           or "schema").strip().lower(),
        "max_calls": int(getattr(settings, "dialogue_v7_max_calls", 40)),
    }


def _v7_config_hash(settings) -> str:
    """Hash the effective v7 prompt and options so config changes invalidate the cache."""
    options = _v7_options(settings)
    return db.dialogue_v7_config_hash({
        "prompt_version": dialogue_v7.PROMPT_VERSION,
        "system_prompt": dialogue_v7.SYSTEM_PROMPT,
        **options,
    })


def _decision_pov(decision: dict | None, characters: list[dict]) -> tuple[str | None, str | None]:
    """Authoritative POV ``(character_id, canonical_name)`` from narration, if bound."""
    if not decision or decision.get("state") not in {"bound", "manual"}:
        return None, None
    character_id = decision.get("character_id")
    if not character_id:
        return None, None
    row = next((item for item in characters
                if item.get("id") == character_id), None)
    if not row:
        return None, None
    name = str(row.get("canonical_name") or row.get("name") or "").strip()
    if not name:
        return None, None
    return character_id, name


def _protected_dialogue(segments: list[dict],
                        corrections: dict[str, str]) -> set[str]:
    """Operator corrections are immutable, including ones saved before this feature."""
    return {row["id"] for row in segments
            if row.get("attribution_source") == "manual"
            or (row["kind"] == "dialogue" and row["text_hash"] in corrections)}


def _v7_cache_hit(cached: dict | None, *, content_hash: str, cast_hash: str,
                  context_hash: str, config_hash: str, route_stamp: str,
                  applied: bool) -> bool:
    return bool(
        cached
        and cached.get("status") in V7_CACHEABLE_STATUSES
        and bool(cached.get("applied")) is applied
        and cached.get("content_hash") == content_hash
        and cached.get("cast_hash") == cast_hash
        and cached.get("context_hash") == context_hash
        and cached.get("config_hash") == config_hash
        and cached.get("prompt_version") == dialogue_v7.PROMPT_VERSION
        and cached.get("route_stamp") == route_stamp)


def _attribute_legacy(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                      segments: list[dict], characters: list[dict],
                      corrections: dict[str, str], content_hash: str,
                      cast_digest: str, cached: dict | None, mode: str,
                      handoff=None) -> dict | None:
    """Legacy dialogue pass, returning the narration decision for shadow capture."""
    # The cast is book-global; the dialogue pass only needs the people who can appear in
    # this chapter. The cache key above stays on the full cast so scoping cannot stale it.
    chapter_text = "\n".join(segment["text"] for segment in segments)
    scoped_cast = _scoped_cast(characters, chapter_text, segments)

    stamp, primary = _attribution_route(engine, settings)
    # ``partial`` and ``skipped`` are final too: unresolved lines already went through the
    # deterministic fallback, and "skipped" means there was nothing the model could change
    # for this content and cast. ``failed`` is retried, because it may be transient.
    if (cached and cached["status"] in {"complete", "partial", "skipped"}
            and cached["content_hash"] == content_hash
            and cached["cast_hash"] == cast_digest
            and cached["prompt_version"] == attribution.PROMPT_VERSION
            and cached["route_stamp"] == stamp):
        log.info("attribution %s: cached", chapter["id"])
        # A cached dialogue pass must never suppress the narrative-voice decision: the
        # two caches are separate, and old rows predate the voice layer entirely.
        return _attribute_narration(engine, settings, chapter, work, allow_llm=True,
                                    route_stamp=stamp, handoff=handoff)

    if primary is None:
        if mode == "required":
            raise RuntimeError("chapter attribution required but no attribution route")
        log.warning("attribution %s: no route; using deterministic fallback", chapter["id"])
        return _attribute_narration(engine, settings, chapter, work, allow_llm=False,
                                    route_stamp=stamp, handoff=handoff)

    protected = _protected_dialogue(segments, corrections)
    routed = llm_registry.open_task(engine, settings, "attribution",
                                    guard=killswitch.guard(engine))
    if routed is None:
        if mode == "required":
            raise RuntimeError("chapter attribution required but the route is unavailable")
        log.warning("attribution %s: route unavailable; using fallback", chapter["id"])
        return _attribute_narration(engine, settings, chapter, work, allow_llm=True,
                                    route_stamp=stamp, handoff=handoff)

    killswitch.ensure_allowed(engine)
    context_tokens, context_source = llm_context.resolve_context_window(
        routed.row, routed.client.provider, settings, routed.model,
        guard=killswitch.guard(engine))
    output_tokens = int(routed.row.get("max_tokens") or 1200)
    log.info("attribution %s: context %d tokens (%s)", chapter["id"],
             context_tokens, context_source)

    # A fresh pass starts from the deterministic ingest baseline for non-manual dialogue
    # rows. Invalidate the old pass first so a paused/failed call cannot leave a cache row
    # claiming the reset rows are still the previous result.
    with engine.begin() as conn:
        db.delete_chapter_attribution(conn, chapter["id"])
        db.set_dialogue_attribution_v7_applied(conn, chapter["id"], False)
        db.reset_dialogue_attribution(conn, chapter["id"])

    try:
        outcome = attribution.attribute_chapter(
            client=routed.client,
            context_tokens=context_tokens,
            output_tokens=output_tokens, chapter=chapter, segments=segments,
            characters=scoped_cast,
            max_calls=int(getattr(settings, "attribution_max_windows", 40)),
            protected=protected)
    except Paused:
        raise
    except Exception as exc:  # pragma: no cover - defensive: never strand a render
        log.warning("attribution %s failed: %s", chapter["id"], exc)
        with engine.begin() as conn:
            db.save_chapter_attribution(
                conn, chapter["id"], content_hash=content_hash, cast_hash=cast_digest,
                prompt_version=attribution.PROMPT_VERSION, route_stamp=stamp,
                status="failed", provider_id=routed.provider_id, model=routed.model,
                context_window=context_tokens, segments_total=len(segments),
                error=str(exc)[:400])
        if mode == "required":
            raise
        return _attribute_narration(engine, settings, chapter, work, allow_llm=True,
                                    client=routed.client, context_tokens=context_tokens,
                                    route_stamp=stamp, handoff=handoff)

    with engine.begin() as conn:
        db.apply_attribution(conn, chapter["id"], outcome.assignments, source="llm")
        db.save_chapter_attribution(
            conn, chapter["id"], content_hash=content_hash, cast_hash=cast_digest,
            prompt_version=attribution.PROMPT_VERSION, route_stamp=stamp,
            status=outcome.status, provider_id=routed.provider_id, model=routed.model,
            context_window=context_tokens, segments_total=len(segments),
            segments_attributed=outcome.answered, windows=outcome.windows,
            error=outcome.error or None)

    if outcome.status == "failed" and mode == "required":
        raise RuntimeError(f"chapter attribution failed: {outcome.error}")

    # Resolve the chapter's narrative voice from context, then bind all non-dialogue
    # prose to it. This is authoritative over the per-line pass: a first-person chapter
    # must not leave most of its interior monologue on the base narrator.
    return _attribute_narration(engine, settings, chapter, work, allow_llm=True,
                                client=routed.client, context_tokens=context_tokens,
                                route_stamp=stamp, handoff=handoff)


def _v7_hashes(engine: sa.Engine, settings, chapter: dict,
               characters: list[dict], pov_id: str | None,
               pov_name: str | None) -> tuple[str, str, str, str]:
    with engine.connect() as conn:
        content_hash = db.dialogue_v7_content_hash(conn, chapter["id"])
    cast_hash = db.dialogue_v7_cast_hash(characters)
    context_hash = db.dialogue_v7_context_hash(
        pov_character_id=pov_id, pov_name=pov_name,
        title=chapter.get("title"), label=chapter.get("pov_label"))
    return content_hash, cast_hash, context_hash, _v7_config_hash(settings)


def _attribute_v7_active(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                         segments: list[dict], characters: list[dict],
                         corrections: dict[str, str], mode: str,
                         handoff=None) -> None:
    """Run narration first (authoritative POV), then v7 dialogue attribution."""
    stamp, primary = _attribution_route(engine, settings)
    decision = _attribute_narration(engine, settings, chapter, work,
                                    allow_llm=True, route_stamp=stamp,
                                    handoff=handoff)
    pov_id, pov_name = _decision_pov(decision, characters)
    content_hash, cast_hash, context_hash, config_hash = _v7_hashes(
        engine, settings, chapter, characters, pov_id, pov_name)
    with engine.connect() as conn:
        cached = db.get_dialogue_attribution_v7(conn, chapter["id"])

    if _v7_cache_hit(cached, content_hash=content_hash, cast_hash=cast_hash,
                     context_hash=context_hash, config_hash=config_hash,
                     route_stamp=stamp, applied=True):
        log.info("dialogue v7 %s: cached", chapter["id"])
        return

    if primary is None:
        if mode == "required":
            raise RuntimeError("chapter attribution required but no attribution route")
        log.warning("dialogue v7 %s: no route; keeping existing rows", chapter["id"])
        return

    routed = llm_registry.open_task(engine, settings, "attribution",
                                    guard=killswitch.guard(engine))
    if routed is None:
        if mode == "required":
            raise RuntimeError("chapter attribution required but the route is unavailable")
        log.warning("dialogue v7 %s: route unavailable; keeping existing rows",
                    chapter["id"])
        return

    killswitch.ensure_allowed(engine)
    context_tokens, context_source = llm_context.resolve_context_window(
        routed.row, routed.client.provider, settings, routed.model,
        guard=killswitch.guard(engine))
    log.info("dialogue v7 %s: context %d tokens (%s)", chapter["id"],
             context_tokens, context_source)

    protected = _protected_dialogue(segments, corrections)
    with engine.begin() as conn:
        db.delete_dialogue_attribution_v7(conn, chapter["id"])
        db.reset_dialogue_attribution(conn, chapter["id"])
        db.delete_chapter_attribution(conn, chapter["id"])

    try:
        outcome = dialogue_v7.run_chapter(
            client=wrap_client(routed.client, handoff), segments=segments,
            characters=characters, chapter=chapter, protected=protected,
            pov_name=pov_name, **_v7_options(settings))
    except Paused:
        raise
    except Exception as exc:
        log.warning("dialogue v7 %s failed: %s", chapter["id"], exc)
        if mode == "required":
            raise RuntimeError(f"chapter attribution failed: {exc}") from exc
        return

    with engine.begin() as conn:
        if outcome.assignments:
            db.apply_attribution(conn, chapter["id"], outcome.assignments,
                                 source="llm")
        db.replace_dialogue_attribution_proposals_v7(
            conn, chapter["id"], outcome.proposals)
        if outcome.status in V7_CACHEABLE_STATUSES:
            db.save_dialogue_attribution_v7(
                conn, chapter["id"], content_hash=content_hash,
                cast_hash=cast_hash, context_hash=context_hash,
                config_hash=config_hash,
                prompt_version=dialogue_v7.PROMPT_VERSION,
                route_stamp=stamp, status=outcome.status, applied=True,
                provider_id=routed.provider_id, model=routed.model,
                context_window=context_tokens,
                groups_total=outcome.groups_total,
                groups_answered=outcome.groups_answered,
                batches=outcome.batches, error=outcome.error or None)
            db.delete_chapter_attribution(conn, chapter["id"])

    if outcome.status == "failed":
        log.warning("dialogue v7 %s: failed (%s)", chapter["id"], outcome.error)
        if mode == "required":
            raise RuntimeError(f"chapter attribution failed: {outcome.error}")


def _attribute_v7_shadow(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                         segments: list[dict], characters: list[dict],
                         corrections: dict[str, str], decision: dict | None,
                         handoff=None) -> None:
    """Compute/store v7 proposals without touching live rows or the legacy cache."""
    try:
        _attribute_v7_shadow_inner(
            engine, settings, chapter, work, segments=segments,
            characters=characters, corrections=corrections,
            decision=decision, handoff=handoff)
    except Paused:
        raise
    except Exception as exc:
        log.warning("dialogue v7 shadow %s failed; legacy result preserved: %s",
                    chapter.get("id"), exc, exc_info=True)


def _attribute_v7_shadow_inner(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                               segments: list[dict], characters: list[dict],
                               corrections: dict[str, str],
                               decision: dict | None, handoff=None) -> None:
    stamp, primary = _attribution_route(engine, settings)
    pov_id, pov_name = _decision_pov(decision, characters)
    content_hash, cast_hash, context_hash, config_hash = _v7_hashes(
        engine, settings, chapter, characters, pov_id, pov_name)
    with engine.connect() as conn:
        cached = db.get_dialogue_attribution_v7(conn, chapter["id"])
    if _v7_cache_hit(cached, content_hash=content_hash, cast_hash=cast_hash,
                     context_hash=context_hash, config_hash=config_hash,
                     route_stamp=stamp, applied=False):
        log.info("dialogue v7 shadow %s: cached", chapter["id"])
        return
    if primary is None:
        log.info("dialogue v7 shadow %s: no route; skipping", chapter["id"])
        return

    routed = llm_registry.open_task(engine, settings, "attribution",
                                    guard=killswitch.guard(engine))
    if routed is None:
        log.info("dialogue v7 shadow %s: route unavailable; skipping", chapter["id"])
        return

    killswitch.ensure_allowed(engine)
    context_tokens, context_source = llm_context.resolve_context_window(
        routed.row, routed.client.provider, settings, routed.model,
        guard=killswitch.guard(engine))
    log.info("dialogue v7 shadow %s: context %d tokens (%s)", chapter["id"],
             context_tokens, context_source)
    protected = _protected_dialogue(segments, corrections)
    with engine.begin() as conn:
        db.delete_dialogue_attribution_v7(conn, chapter["id"])
    outcome = dialogue_v7.run_chapter(
        client=wrap_client(routed.client, handoff), segments=segments,
        characters=characters, chapter=chapter, protected=protected,
        pov_name=pov_name, **_v7_options(settings))

    with engine.begin() as conn:
        db.replace_dialogue_attribution_proposals_v7(
            conn, chapter["id"], outcome.proposals)
        if outcome.status in V7_CACHEABLE_STATUSES:
            db.save_dialogue_attribution_v7(
                conn, chapter["id"], content_hash=content_hash,
                cast_hash=cast_hash, context_hash=context_hash,
                config_hash=config_hash,
                prompt_version=dialogue_v7.PROMPT_VERSION,
                route_stamp=stamp, status=outcome.status, applied=False,
                provider_id=routed.provider_id, model=routed.model,
                context_window=context_tokens,
                groups_total=outcome.groups_total,
                groups_answered=outcome.groups_answered,
                batches=outcome.batches, error=outcome.error or None)
    if outcome.status == "failed":
        log.warning("dialogue v7 shadow %s: failed (%s)",
                    chapter["id"], outcome.error)
    else:
        log.info("dialogue v7 shadow %s: status=%s groups=%d/%d batches=%d",
                 chapter["id"], outcome.status, outcome.groups_answered,
                 outcome.groups_total, outcome.batches)


def _attribute_chapter(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                       handoff=None) -> None:
    """Attribute dialogue and narration for one chapter, lazily, before rendering.

    A complete cached pass is reused. Accepted LLM assignments are written in one
    transaction; every line the model leaves unresolved keeps its deterministic ingest
    guess (dialogue) or goes through the first-person fallback (narration).
    """
    own_handoff = handoff is None
    if own_handoff:
        handoff = MemoryHandoff(settings)
    try:
        _attribute_chapter_pass(engine, settings, chapter, work, handoff=handoff)
    finally:
        if own_handoff:
            handoff.close()
    if own_handoff and handoff.released_tts and not handoff.memory_verified:
        raise RuntimeError(
            "TTS memory handoff failed: worker memory unsafe after local Ollama "
            "attribution")


def _attribute_chapter_pass(engine: sa.Engine, settings, chapter: dict, work: dict, *,
                            handoff=None) -> None:
    mode = getattr(settings, "llm_attribution", "auto")
    if mode == "off":
        _attribute_narration(engine, settings, chapter, work, allow_llm=False,
                             handoff=handoff)
        return
    if (settings.llm_provider or "").strip().lower() in {"none", "off"}:
        if mode == "required":
            raise RuntimeError("chapter attribution required but the LLM provider is disabled")
        _attribute_narration(engine, settings, chapter, work, allow_llm=False,
                             handoff=handoff)
        return

    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
        if not segments:
            return
        characters = db.list_characters(conn, work["id"])
        corrections = {row["segment_text_hash"]: row["speaker_name"]
                       for row in db.list_dialogue_corrections(conn, work["id"])}
        content_hash = db.chapter_content_hash(conn, chapter["id"])
        cast_digest = db.cast_hash(characters)
        cached = db.get_chapter_attribution(conn, chapter["id"])

    # Apply operator corrections before anything else: a correction made after ingest
    # must win over both the stored guess and the LLM pass.
    manual: dict[str, str] = {}
    with engine.begin() as conn:
        for segment in segments:
            if segment["kind"] != "dialogue":
                continue
            name = corrections.get(segment["text_hash"])
            if not name:
                continue
            character_id = _character_id_for(conn, work["id"], name)
            if character_id:
                manual[segment["id"]] = character_id
        if manual:
            db.apply_attribution(conn, chapter["id"], manual, source="manual")

    engine_name = _dialogue_engine(settings, work)
    if engine_name == "legacy":
        _attribute_legacy(engine, settings, chapter, work, segments=segments,
                          characters=characters, corrections=corrections,
                          content_hash=content_hash, cast_digest=cast_digest,
                          cached=cached, mode=mode, handoff=handoff)
        return
    if engine_name == "v7":
        _attribute_v7_active(engine, settings, chapter, work, segments=segments,
                             characters=characters, corrections=corrections,
                             mode=mode, handoff=handoff)
        return
    decision = _attribute_legacy(
        engine, settings, chapter, work, segments=segments, characters=characters,
        corrections=corrections, content_hash=content_hash, cast_digest=cast_digest,
        cached=cached, mode=mode, handoff=handoff)
    _attribute_v7_shadow(engine, settings, chapter, work, segments=segments,
                         characters=characters, corrections=corrections,
                         decision=decision, handoff=handoff)


def _has_speech(text: str) -> bool:
    """Whether the TTS form has anything to say.

    Check the form actually sent to the provider, not the raw markdown: a heading that is
    only a page marker becomes empty after ``speakable()`` and must stay silent instead of
    poisoning a whole batch with an empty line. Punctuation alone is still silence.
    """
    return any(char.isalnum() for char in speakable(text))


def _heal_chapter_text(engine: sa.Engine, chapter: dict, segments: list[dict],
                       work_language: str) -> str:
    """Persist cleaned text and per-segment language before planning a render.

    A wrong stored language is not cosmetic: the provider routes a segment to that
    language's phonemizer. Cleaning here heals books ingested before the OCR/script
    fixes, and the stored hashes keep the segment cache truthful.
    """
    cleaned = clean_ocr_texts([segment["text"] for segment in segments])
    chapter_language = detect_document_language("\n".join(cleaned), work_language)
    changes: list[tuple[str, str, str, str, int, str]] = []
    for segment, text in zip(segments, cleaned):
        language = detect_segment_language(text, chapter_language)
        if text == segment["text"] and language == segment["language"]:
            continue
        phon = speakable(text)
        changes.append((segment["id"], text, sha256_hex(text), sha256_hex(phon),
                        len(text), language))
        segment["text"] = text
        segment["language"] = language
        segment["text_hash"] = changes[-1][2]
        segment["phon_hash"] = changes[-1][3]
        segment["char_count"] = len(text)
    if changes:
        with engine.begin() as conn:
            for segment_id, text, text_hash, phon_hash, char_count, language in changes:
                conn.execute(sa.update(db.narration_segments)
                             .where(db.narration_segments.c.id == segment_id)
                             .values(text=text, text_hash=text_hash,
                                     phon_hash=phon_hash, char_count=char_count,
                                     language=language))
        log.info("text %s: %d segment(s) cleaned/relabelled from text",
                 chapter["id"], len(changes))
    return chapter_language


def handle(engine: sa.Engine, job: dict, settings) -> None:
    killswitch.ensure_allowed(engine)
    ensure_media_bytes(settings)
    provider = get_provider(settings, engine)
    render_set_id = job["target_id"]

    with engine.connect() as conn:
        render_set = db.get_render_set(conn, render_set_id)
        chapter = db.get_chapter(conn, render_set["chapter_id"])
        work = db.work_for_chapter(conn, chapter["id"])
        profiles = db.list_voice_profiles(conn, work["id"])

        # Phase 6: hard stop when the book (or the global) generation budget is spent.
        if db.exceeds_budget(conn, scope="book", entity_id=work["id"]):
            raise BudgetExceeded(f"book generation budget exceeded: {work['id']}")
        if db.exceeds_budget(conn, scope="global", entity_id=""):
            raise BudgetExceeded("global generation budget exceeded")
        # Phase 7 flags: cloning off by default; multilingual voice pick is a stub.
        cloning_enabled = bool(db.get_flag_value(conn, "cloning_enabled"))
        multilingual = bool(db.get_flag_value(conn, "multilingual_enabled"))
        segments = db.chapter_segments(conn, chapter["id"])

    # Legacy rows may still carry OCR furniture and the upload/catalogue language:
    # detection used to be gated behind a flag, and a wrong declaration stuck to every
    # segment. Clean and re-detect before planning so old books heal on their next
    # render too. The render key includes text, phon and language, so healed rows
    # cannot reuse the wrong audio.
    _heal_chapter_text(engine, chapter, segments, work["language"])
    languages = {segment["language"] for segment in segments}

    # Stop before attribution, planning or synthesis. The provider chain deliberately
    # ends with a fake voice and engines downgrade unsupported languages to a default
    # phonemizer, so without this check a book in an unsupported language would "succeed"
    # with wrong-sounding audio (or beeps) and burn the generation budget.
    try:
        require_supported_languages(provider, languages)
    except UnsupportedLanguage:
        with engine.begin() as conn:
            db.set_render_set_status(conn, render_set_id, "failed")
        raise

    handoff = MemoryHandoff(settings)
    try:
        _attribute_chapter(engine, settings, chapter, work, handoff=handoff)
    finally:
        handoff.close()
    if handoff.released_tts:
        if not handoff.memory_verified:
            raise RuntimeError(
                "TTS memory handoff failed: worker memory unsafe after local Ollama "
                "attribution")
        # The cached TTS provider was closed to make room for the local model; rebuild
        # it only after memory verification succeeded.
        provider = get_provider(settings, engine)
    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
    if not segments:
        raise RuntimeError("chapter has no narration segments")

    base = next((p for p in profiles if p["character_id"] is None), None)
    by_character = {p["character_id"]: p for p in profiles if p["character_id"]}
    if base is None:
        raise RuntimeError("work has no base voice profile")

    model = model_block(model_id=provider.model_id, version=provider.model_version,
                        weights_sha256=provider.weights_sha256)

    plan = []
    for segment in segments:
        profile = by_character.get(segment["character_id"], base)
        if cloning_enabled or profile.get("source_type") != "clone":
            preset_id = profile["preset_id"] or base["preset_id"]
        else:
            # Phase 7: voice cloning is off by default — fall back to the base voice.
            preset_id = base["preset_id"]
        if multilingual:
            # Language is already part of the render key. Only pick a different preset
            # when the provider exposes trait metadata; otherwise keep the persona voice
            # chosen at ingest instead of a random rotation voice.
            traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
            if traits:
                persona = dict(profile["persona"])
                persona["language"] = segment["language"]
                presets = provider.presets
                if profile is not base and base.get("preset_id"):
                    # Never lend the base voice to a character on another language.
                    presets = [preset for preset in presets
                               if preset != base["preset_id"]] or presets
                preset_id, _ = db.pick_voice_preset(
                    persona, presets, profile.get("character_id") or "base",
                    traits)
        voice = voice_block(source="preset", revision=int(profile["revision"]),
                            preset_id=preset_id)
        speed = float((profile["params"] or {}).get("speed", 1.0))
        # The seed is derived from the text, not from the segment id: two books that share a
        # line must produce the same key, otherwise the shared cache is a per-book cache.
        seed = int(sha256_hex(segment["text"])[:8], 16) % (2 ** 31)
        key = render_key(
            text=segment["text"],
            phon=speakable(segment["text"]),
            lang=segment["language"],
            spk=speaker_identity(voice),
            voice=voice,
            model=model,
            params=params_block(seed=seed, speed=speed),
            perf=perf_block(emotion=segment["emotion"], intensity=segment["intensity"],
                            pace=segment["pace"], style=segment["style"]),
            policy=render_set["policy_version"],
            pre=POLICY_VERSION,
        )
        plan.append({
            "segment": segment, "key": key, "profile": profile, "voice": voice,
            "speed": speed, "seed": seed,
            "silent": not _has_speech(segment["text"]),
        })

    keys = [item["key"] for item in plan]
    unique_keys = list(dict.fromkeys(keys))
    with engine.begin() as conn:
        existing = db.existing_render_keys(conn, unique_keys)
        # A killed worker can leave claims behind for keys it already rendered. Those keys
        # are no longer work, so drop their claims as part of planning; otherwise the claims
        # linger after a successful retry even though the audio is safely cached.
        db.release_claims(conn, list(existing))
        missing = [key for key in unique_keys if key not in existing]
        claimed = db.claim_render_keys(conn, missing, job["id"])
        db.update_render_progress(conn, render_set_id, len(existing), len(unique_keys))

    # Two identical lines in one chapter share a key and therefore one render.
    to_render: list[dict] = []
    queued: set[str] = set()
    for item in plan:
        if item["key"] in claimed and item["key"] not in queued:
            queued.add(item["key"])
            to_render.append(item)

    log.info("plan  %s: %d segments, %d unique, %d cached, %d to render",
             chapter["id"], len(plan), len(unique_keys), len(existing), len(to_render))

    stats = {
        "segments": len(plan), "unique_keys": len(unique_keys),
        "cached": len(existing),
        "synthesized": 0,
        "silent": sum(1 for item in plan if item.get("silent")),
        "fallbacks": 0,
        "fake_segments": 0,
        "sample_rates": set(),
    }
    done = len(existing)
    for batch in _batches(to_render):
        killswitch.ensure_allowed(engine)
        # A stop request between batches requeues the job instead of letting
        # systemd kill the process mid-synthesis after its stop timeout.
        aab_jobs.check_cancelled()
        # An operator pause stops at the same safe boundary; rendered segments stay cached.
        aab_jobs.check_paused(engine, job["id"])
        batch_stats = _render_batch(engine, job, settings, provider, render_set,
                                    chapter, work, batch)
        stats["synthesized"] += batch_stats["synthesized"]
        stats["fallbacks"] += batch_stats["fallbacks"]
        stats["fake_segments"] += batch_stats["fake_segments"]
        stats["sample_rates"].update(batch_stats["sample_rates"])
        done += len(batch)
        with engine.begin() as conn:
            db.update_progress(conn, job["id"], done, len(unique_keys))
            db.update_render_progress(conn, render_set_id, done, len(unique_keys))

    with engine.begin() as conn:
        db.release_claims(conn, list(claimed))

    _finalise(engine, settings, render_set, chapter, work, plan,
              job=job, stats=stats)


def _batches(items: list[dict]) -> list[list[dict]]:
    """Group by voice while keeping ordinal order inside each group."""
    groups: dict[str, list[dict]] = {}
    for item in items:
        groups.setdefault(item["profile"]["id"], []).append(item)
    batches: list[list[dict]] = []
    for group in groups.values():
        for start in range(0, len(group), BATCH_LINES):
            batches.append(group[start:start + BATCH_LINES])
    return batches


def _render_batch(engine, job, settings, provider, render_set, chapter, work,
                  batch) -> dict:
    from aab_providers import AudioPart, InvalidText, TTSLine, Voice

    first = batch[0]
    voiced = [item for item in batch if not item.get("silent")]
    lines = [
        TTSLine(
            line_id=item["segment"]["id"],
            text=speakable(item["segment"]["text"]),
            lang=item["segment"]["language"],
            emotion=item["segment"]["emotion"],
            intensity=int(item["segment"]["intensity"]),
            pace=item["segment"]["pace"],
            style=item["segment"]["style"],
            seed=item["seed"],
        )
        for item in voiced
    ]
    validator = getattr(provider, "validate_text", None)
    if validator is not None:
        for item, line in zip(voiced, lines, strict=True):
            bad = validator(line.text)
            if not bad:
                continue
            detail = {
                "segment_id": item["segment"]["id"],
                "ordinal": item["segment"]["ordinal"],
                "provider": {"id": provider.id, "model_id": provider.model_id},
                "unsupported_count": len(bad),
                "reason": "invalid_text",
            }
            with engine.begin() as conn:
                db.record_job_event(conn, job["id"], "tts.text_invalid", detail)
            log.error("tts.text_invalid job=%s segment=%s ordinal=%s provider=%s "
                      "unsupported=%d", job["id"], item["segment"]["id"],
                      item["segment"]["ordinal"], provider.id, len(bad))
            raise InvalidText(
                f"segment {item['segment']['ordinal']} cannot be read by "
                f"{provider.id} ({len(bad)} unsupported character(s)); refusing to "
                "publish bad audio",
                detail=detail)

    voice = Voice(preset_id=first["voice"]["preset_id"], revision=first["voice"]["rev"],
                  speed=first["speed"])
    outcome = None
    if lines:
        synthesize_with_meta = getattr(provider, "synthesize_with_meta", None)
        if synthesize_with_meta is not None:
            outcome = synthesize_with_meta(
                lines, voice,
                context={"job_id": job["id"], "render_set_id": render_set["id"]})
            parts = outcome.parts
        else:
            parts = provider.synthesize(lines, voice)
    else:
        parts = []
    by_line = {part.line_id: part for part in parts}
    # Provenance is the engine that actually spoke, not the chain's first entry. This
    # keeps the cache truthful after a real fallback and makes fake audio identifiable.
    actual_model_id = outcome.model_id if outcome else provider.model_id
    actual_model_version = outcome.model_version if outcome else provider.model_version
    silent_pcm = silence(60)
    silent_part = AudioPart(line_id="", pcm=silent_pcm, sample_rate=SAMPLE_RATE,
                            duration_ms=60)

    fallback_detail = None
    if outcome is not None and outcome.fallback_used and voiced:
        first_failed = outcome.attempts[0]
        last_failed = outcome.attempts[-1]
        fallback_detail = {
            "from": {"id": first_failed.provider_id,
                     "model_id": first_failed.model_id},
            "to": {"id": outcome.provider_id, "model_id": outcome.model_id,
                   "fake": outcome.fake},
            "reason": {"code": last_failed.error_code,
                       "message": last_failed.message},
            "batch": {"count": len(voiced),
                      "first_ordinal": voiced[0]["segment"]["ordinal"],
                      "last_ordinal": voiced[-1]["segment"]["ordinal"]},
            "segment_ids": [item["segment"]["id"] for item in voiced],
            "attempts": [{"provider_id": attempt.provider_id,
                          "code": attempt.error_code}
                         for attempt in outcome.attempts],
        }

    qc_failures: list[str] = []
    with engine.begin() as conn:
        if fallback_detail is not None:
            db.record_job_event(conn, job["id"], "provider_fallback",
                                fallback_detail)
        for item in batch:
            if item.get("silent"):
                part = silent_part
            else:
                part = by_line.get(item["segment"]["id"])
            if part is None:
                continue
            safe = item["key"].replace(":", "_")
            path = settings.media_dir / "segments" / safe[:2] / f"{safe}.wav"
            write_wav(path, part.pcm, part.sample_rate)
            relative = str(path.relative_to(settings.media_dir))
            if item.get("silent"):
                qc = QCResult(True, [])
            else:
                qc = qc_part(part)
                if settings.qc_asr:
                    asr = qc_roundtrip(part, item["segment"]["text"])
                    qc = QCResult(qc.passed and asr.passed, qc.notes + asr.notes)
            if not qc.passed:
                # Per-segment status still lands in the DB/manifest; logs get one
                # summary per batch instead of dozens of near-identical lines.
                qc_failures.append(f"{item['key']} ({'; '.join(qc.notes)})")
            asset_id = db.insert_asset(
                conn, kind="audio_segment", path=relative,
                sha256=sha256_hex(part.pcm), size=len(part.pcm),
                mime="audio/wav", duration_ms=part.duration_ms,
            )
            db.insert_render(
                conn,
                render_key=item["key"],
                segment_id=item["segment"]["id"],
                asset_id=asset_id,
                voice_profile_id=item["profile"]["id"],
                voice_profile_rev=int(item["profile"]["revision"]),
                model_id=actual_model_id,
                model_version=actual_model_version,
                render_set_id=render_set["id"],
                duration_ms=part.duration_ms,
                shareable=bool(work["shareable"]),
                qc_status="passed" if qc.passed else "failed",
            )
            db.record_spend(conn, scope="book", entity_id=work["id"],
                            quantity_ms=part.duration_ms, cache_read=False)

    if qc_failures:
        preview = "; ".join(qc_failures[:3])
        if len(qc_failures) > 3:
            preview += f"; +{len(qc_failures) - 3} more"
        log.warning("qc.fail %d/%d segments in batch: %s",
                    len(qc_failures), len(batch), preview)

    fake = bool(outcome.fake) if outcome else bool(getattr(provider, "is_fake", False))
    return {
        "synthesized": len(parts),
        "fallbacks": 1 if fallback_detail is not None else 0,
        "fake_segments": len(parts) if fake else 0,
        "sample_rates": {part.sample_rate for part in parts},
    }


def _finalise(engine, settings, render_set, chapter, work, plan, *,
              job, stats) -> None:
    keys = [item["key"] for item in plan]
    with engine.connect() as conn:
        renders = db.renders_for_keys(conn, keys)

    available = [(item, renders[item["key"]]) for item in plan if item["key"] in renders]
    complete = len(available) == len(plan)
    generation = int(render_set.get("render_generation") or 1)
    voice_digest = db.voice_hash([{
        "segment_id": item["segment"]["id"],
        "profile_id": item["profile"]["id"],
        "revision": item["profile"]["revision"],
        "preset_id": item["voice"]["preset_id"],
    } for item in plan])

    chapter_dir = (settings.media_dir / "books" / work["id"] / "chapters"
                   / f"{chapter['ordinal']:03d}")
    chapter_dir.mkdir(parents=True, exist_ok=True)

    master_rel = None
    total_ms = 0
    master_report = None
    if available:
        paths = [settings.media_dir / row["path"] for _, row in available]
        gaps = [int(item["segment"]["gap_after_ms"]) for item, _ in available]
        # A generation-specific master means the old URL keeps serving the old audio
        # until this render publishes a new manifest, and no client cache can confuse
        # the replacement with the file it replaced.
        master, master_report = build_master_with_report(
            paths, gaps, chapter_dir / f"master-g{generation}")
        total_ms = duration_ms(master)
        master_rel = str(master.relative_to(settings.media_dir))

    manifest = {
        "chapter_id": chapter["id"],
        "chapter_title": chapter["title"],
        "chapter_ordinal": chapter["ordinal"],
        "work_id": work["id"],
        "render_set_id": render_set["id"],
        "render_generation": generation,
        "voice_hash": voice_digest,
        "policy_version": render_set["policy_version"],
        "model_family": render_set["model_family"],
        "duration_ms": total_ms,
        "complete": complete,
        "segment_count": len(plan),
        "rendered_count": len(available),
        "master_url": f"/media/{master_rel}" if master_rel else None,
        "segments": [
            {
                "ordinal": item["segment"]["ordinal"],
                "segment_id": item["segment"]["id"],
                "render_key": item["key"],
                "kind": item["segment"]["kind"],
                "speaker": item["segment"]["canonical_name"] or "base",
                "text": item["segment"]["text"],
                "duration_ms": row["duration_ms"],
                "qc_status": row["qc_status"],
            }
            for item, row in available
        ],
    }
    manifest_path = chapter_dir / "manifest.json"
    temporary = chapter_dir / f".manifest-g{generation}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2))
    # Publish the new manifest in one filesystem operation. Until this line the old
    # manifest and old master are still served, so a failed re-render never breaks
    # playback.
    os.replace(temporary, manifest_path)

    with engine.begin() as conn:
        db.set_render_outputs(
            conn, render_set["id"],
            master_path=master_rel,
            manifest_path=str(manifest_path.relative_to(settings.media_dir)),
            status="ready" if complete else "ready_with_gaps",
            progress=len(available), total=len(plan),
            voice_hash=voice_digest,
        )
        # A new master can be shorter than the one a listener saved against; re-fit
        # their position now so no client resumes past the end and skips the chapter.
        db.reconcile_progress_duration(conn, chapter_id=chapter["id"],
                                       duration_ms=total_ms)
        summary = {key: value for key, value in stats.items()
                   if key != "sample_rates"}
        summary["sample_rates"] = sorted(stats["sample_rates"])
        summary["duration_ms"] = total_ms
        db.record_job_event(conn, job["id"], "tts.render_summary", summary)
        if master_report is not None and master_report.mixed:
            db.record_job_event(conn, job["id"], "audio.master", {
                "rates": {str(rate): count for rate, count
                          in sorted(master_report.input_rates.items())},
                "normalized": master_report.normalized,
                "mixed": master_report.mixed,
            })
    log.info("tts.render_summary job=%s segments=%d cached=%d synthesized=%d "
             "silent=%d fallbacks=%d fake=%d rates=%s", job["id"],
             stats["segments"], stats["cached"], stats["synthesized"],
             stats["silent"], stats["fallbacks"], stats["fake_segments"],
             summary["sample_rates"])
    if master_report is not None and master_report.mixed:
        log.info("audio.master job=%s rates=%s normalized=%d", job["id"],
                 master_report.input_rates, master_report.normalized)
    log.info("ready %s: %d/%d segments, master %s", render_set["id"],
             len(available), len(plan), master_rel)
    if settings.prune_segments_after_master:
        _prune_segment_audio(engine, settings, render_set["id"], chapter)


def _prune_segment_audio(engine: sa.Engine, settings, render_set_id: str,
                        chapter: dict) -> None:
    """Delete per-segment WAVs once the chapter master is published.

    The manifest and bookmarks point at the master, so segments are only a render
    cache. Rows and files are removed together, never one without the other: a later
    render re-synthesises instead of trusting audio that is gone.
    """
    with engine.begin() as conn:
        paths = db.prune_renders(conn, render_set_id)
    removed = 0
    for relative in paths:
        try:
            (settings.media_dir / relative).unlink()
            removed += 1
        except OSError:
            continue
    if removed:
        log.info("prune %s: %d segment render(s) removed", chapter["id"], removed)
