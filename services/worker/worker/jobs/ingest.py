"""Turn an uploaded file into chapters, blocks, characters and narration segments."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
import aab_jobs
from aab_core import AabError, Paused, ensure_media_bytes, sha256_hex
from aab_core.minhash import minhash_signature
from aab_ingest import (COVER_EXT, Chapter, DiffLog, ParsedBook, clean_chapter_text,
                        clean_ocr_texts, correct_spellings,
                        detect_document_language, detect_segment_language,
                        language_code, parse)
from aab_llm import registry as llm_registry
from aab_llm import websearch
from aab_llm.client import ChatClient
from aab_llm.characters import (CastCandidate, LLMCharacter, ResolvedCast, _body_text,
                                _front_matterish, _quote_in_source, find_base_characters,
                                merge_characters, resolve_cast)
from aab_llm.ocr import OcrError, ocr_provider_from_settings
from aab_llm.parse_scanned import (ScannedStructure, detect_structure, iter_chapters,
                                   parse_scanned_pdf)
from aab_llm.structure import resolve_book_structure
from aab_llm.titles import apply_chapter_titles, clean_chapter_titles
from aab_providers import UnsupportedLanguage, require_supported_languages
from aab_story import (Unit, analyse_chapter, collect_cast_context, dialogue_certainty,
                       extract_cast, extract_scenes, extract_summary, infer_genders,
                       merge_short, split_blocks)
from aab_tts import speakable, split_for_tts

from .. import killswitch
from .common import get_provider

log = logging.getLogger("aab.ingest")

EVIDENCE_LIMIT = 10


@dataclass
class _Clients:
    """One client per routed task, resolved once per job from the provider registry."""

    vision: ChatClient | None = None
    chapters: ChatClient | None = None
    cast: ChatClient | None = None
    stamp: str = ""


@dataclass
class _State:
    """Cast and correction state shared by every chapter of one ingest."""

    # Keys are casefolded names → character id. Values in ``speaker_names`` keep the
    # original spelling for the attribution regex.
    name_to_id: dict[str, str] = field(default_factory=dict)
    speaker_names: list[str] = field(default_factory=list)
    overrides: dict[str, str] = field(default_factory=dict)
    total_segments: int = 0

    def add(self, name: str, character_id: str, aliases: list[str] | None = None) -> None:
        key = name.casefold()
        if key not in self.name_to_id:
            self.name_to_id[key] = character_id
            if name not in self.speaker_names:
                self.speaker_names.append(name)
        for alias in aliases or []:
            self.name_to_id.setdefault(alias.casefold(), character_id)
            # Aliases must reach dialogue attribution. Without them "Addie" is not a
            # candidate even when the accepted character is "Adeline Reilly".
            if alias and alias not in self.speaker_names:
                self.speaker_names.append(alias)


def _resolve_clients(engine: sa.Engine, settings) -> _Clients:
    """Resolve the routed tasks once; a job never re-reads the registry per chapter."""
    # ``AAB_LLM_PROVIDER=none`` remains a global kill switch for rules-only deployments and
    # for the deterministic test suite; it does not delete the admin-managed registry.
    if (settings.llm_provider or "").strip().lower() in {"none", "off"}:
        return _Clients()
    guard = killswitch.guard(engine)
    config = llm_registry.load(engine, settings, guard=guard)
    return _Clients(
        vision=config.client("vision"),
        chapters=config.client("chapters"),
        cast=config.client("cast"),
        stamp=config.stamp,
    )


class _GuardedOcr:
    """Re-checks the kill switch immediately before each OCR request."""

    def __init__(self, provider, engine: sa.Engine):
        self._provider = provider
        self._engine = engine

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def ocr_page(self, pdf_path: str, page_number: int) -> str:
        killswitch.ensure_allowed(self._engine)
        return self._provider.ocr_page(pdf_path, page_number)


def _structure_resolver(client: ChatClient | None, settings, language: str):
    """Optional outline planner handed to the pure splitter.

    The splitter calls it only when the rule split looks suspicious, and keeps its own
    result when the planner returns None or fails.
    """
    if client is None or not getattr(client, "available", True):
        return None
    if getattr(settings, "llm_structure", "auto") == "off":
        return None

    def resolve(text: str):
        return resolve_book_structure(text, client, language=language)

    return resolve


def handle(engine: sa.Engine, job: dict, settings) -> None:
    killswitch.ensure_allowed(engine)
    ensure_media_bytes(settings)
    revision_id = job["target_id"]
    with engine.connect() as conn:
        revision = db.get_revision(conn, revision_id)
        work = db.get_work(conn, revision["work_id"])

    provider = get_provider(settings, engine)
    source = Path(revision["source_path"])
    clients = _resolve_clients(engine, settings)
    is_pdf = source.suffix.lower() == ".pdf"
    ocr = (ocr_provider_from_settings(settings, client=clients.vision,
                                      language=work["language"])
           if is_pdf else None)
    if ocr is not None:
        ocr = _GuardedOcr(ocr, engine)

    parsed = None
    try:
        parsed = parse(source.name, source.read_bytes(), work["language"],
                       structure_resolver=_structure_resolver(
                           clients.chapters, settings, work["language"]))
    except AabError as exc:
        # No text layer (a scan): read the front matter first, insert the chapter list,
        # then stream chapter bodies in. Fall back to the legacy full-book OCR path
        # when the structure cannot be found. OCR only makes sense for PDFs.
        if not is_pdf:
            with engine.begin() as conn:
                db.set_revision_status(conn, revision_id, "failed", error=str(exc))
                db.set_work_status(conn, work["id"], "failed")
            raise
        structure = None
        try:
            structure = detect_structure(str(source), settings, clients.chapters,
                                         language=work["language"], ocr_provider=ocr)
        except OcrError as ocr_exc:
            log.warning("scanned-PDF structure detection unavailable: %s", ocr_exc)
        if structure is not None:
            _ingest_streamed(engine, job, settings, work, revision_id, str(source),
                             structure, clients, provider, ocr)
            return
        # OCR alone is enough: without an LLM chapter route, parse_scanned_pdf falls back
        # to rule-based chapter splits over the OCR text (tesseract is the fast default).
        try:
            scanned = parse_scanned_pdf(str(source), settings, clients.chapters,
                                        language=work["language"], ocr_provider=ocr)
        except OcrError as ocr_exc:
            scanned = None
            log.warning("scanned-PDF OCR unavailable: %s", ocr_exc)
        if scanned is not None and scanned.chapters:
            parsed = scanned
        if parsed is None:
            with engine.begin() as conn:
                db.set_revision_status(conn, revision_id, "failed", error=str(exc))
                db.set_work_status(conn, work["id"], "failed")
            raise

    if parsed is not None:
        # The document's own metadata wins over the upload form: an EPUB declares its
        # language, and the narrator bank/OCR/chapter rules must follow the text. But
        # scanned text and many catalogue records are wrong (Hindi/Sanskrit imports are
        # routinely tagged ``en``), so a strongly non-Latin script overrides it.
        declared = language_code(parsed.language) or work["language"]
        full_text = "\n\n".join(chapter.text for chapter in parsed.chapters)
        detected = detect_document_language(full_text, declared)
        if detected != work["language"]:
            log.info("language %s: %s -> %s (detected from text)",
                     revision_id, work["language"], detected)
            with engine.begin() as conn:
                db.set_work_language(conn, work["id"], detected)
                db.set_revision_language(conn, revision_id, detected)
        work["language"] = detected
        # Stop before OCR/cast/segment work if the active engines cannot speak it; a
        # retry is cheap once the operator picks a different engine.
        try:
            require_supported_languages(provider, [detected])
        except UnsupportedLanguage as exc:
            _fail(engine, revision_id, work["id"], exc)
            raise

    _store_cover(engine, settings, work, parsed)
    _ingest_parsed(engine, settings, work, revision_id, parsed, clients, provider)


def _store_cover(engine: sa.Engine, settings, work: dict, parsed: ParsedBook) -> None:
    """Cache embedded cover art beside the work's audio and record its media URL."""
    cover = getattr(parsed, "cover", None)
    if not cover:
        return
    data, mime = cover
    ext = COVER_EXT.get(mime)
    if not ext:
        return
    target = settings.media_dir / "books" / work["id"] / f"cover{ext}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError:
        log.warning("could not cache cover for %s", work["id"], exc_info=True)
        return
    try:
        with engine.begin() as conn:
            db.set_work_cover(conn, work["id"], f"/media/books/{work['id']}/cover{ext}")
    except sa.exc.SQLAlchemyError:
        log.warning("could not record cover for %s", work["id"], exc_info=True)


# ---------------------------------------------------------------- cast resolution

def _voice_kwargs(provider, settings) -> dict:
    traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
    return {
        "voice_traits": traits,
        "persona_voices": bool(getattr(settings, "persona_voices", True)),
    }


def _ensure_voices(conn, work_id: str, provider, settings) -> None:
    language = db.get_work(conn, work_id).get("language")
    db.ensure_voices(conn, work_id, provider.model_id, provider.presets,
                     language=language, **_voice_kwargs(provider, settings))


def _resolve_cast(settings, client: ChatClient | None, candidates: list[CastCandidate],
                  sample_text: str) -> ResolvedCast:
    mode = getattr(settings, "llm_verify_cast", "auto")
    limit = getattr(settings, "cast_verify_limit", 24)
    if mode == "off":
        return resolve_cast(candidates, None, sample_text=sample_text, limit=limit)
    if client is None or not getattr(client, "available", True):
        if mode == "required":
            raise RuntimeError(
                "AAB_LLM_VERIFY_CAST=required but no LLM provider is available")
        return resolve_cast(candidates, None, sample_text=sample_text, limit=limit)
    result = resolve_cast(candidates, client, sample_text=sample_text, limit=limit)
    if result.fallback and mode == "required":
        raise RuntimeError("LLM cast verification failed; AAB_LLM_VERIFY_CAST=required")
    return result


def _heuristic_candidates(cast, text: str, evidence: dict[str, list[str]],
                          settings) -> list[CastCandidate]:
    context = collect_cast_context(
        text, cast.names,
        per_name=max(4, getattr(settings, "cast_context_snippets", 2)))
    context = {name: [snippet for snippet in snippets
                      if not _front_matterish(snippet)]
               for name, snippets in context.items()}
    evidence = {name: [quote for quote in quotes if not _front_matterish(quote)]
                for name, quotes in evidence.items()}
    return [
        CastCandidate(
            name=name,
            aliases=tuple(cast.aliases.get(name, [])),
            evidence=tuple(evidence.get(name, [])),
            context=tuple(context.get(name, [])),
            role=cast.roles.get(name),
            score=cast.scores.get(name, 0.0),
            speech_hits=cast.speech_hits.get(name, 0),
        )
        for name in cast.names
    ]


def _llm_candidates(characters: list[LLMCharacter], text: str,
                    settings) -> list[CastCandidate]:
    context = collect_cast_context(
        text, [char.name for char in characters],
        per_name=getattr(settings, "cast_context_snippets", 2))
    return [
        CastCandidate(
            name=char.name,
            aliases=tuple(char.aliases),
            evidence=tuple(char.evidence) or tuple(context.get(char.name, [])),
            context=tuple(context.get(char.name, [])),
            role=char.role,
            source="llm",
        )
        for char in characters
    ]


def _merge_candidates(candidates: list[CastCandidate]) -> list[CastCandidate]:
    """First source wins; later sources may only add aliases/evidence."""
    out: list[CastCandidate] = []
    by_name: dict[str, int] = {}
    for candidate in candidates:
        key = candidate.name.casefold()
        if key in by_name:
            index = by_name[key]
            previous = out[index]
            aliases = list(dict.fromkeys([*previous.aliases, *candidate.aliases]))
            evidence = list(dict.fromkeys([*previous.evidence, *candidate.evidence]))
            context = list(dict.fromkeys([*previous.context, *candidate.context]))
            out[index] = CastCandidate(
                name=previous.name, aliases=tuple(aliases), evidence=tuple(evidence),
                context=tuple(context), role=previous.role or candidate.role,
                score=max(previous.score, candidate.score),
                speech_hits=max(previous.speech_hits, candidate.speech_hits),
                source=previous.source,
            )
            continue
        by_name[key] = len(out)
        out.append(candidate)
    return out


def _web_candidates(work: dict, settings, client: ChatClient | None,
                    sample_text: str) -> list[CastCandidate]:
    """Last-resort hints from web search; every name must still be verified in the text."""
    if client is None or not getattr(client, "available", True):
        return []
    query = " ".join(part for part in ("characters", work.get("title"),
                                       work.get("author")) if part)
    results = websearch.search(query, settings)
    web_text = websearch.results_text(results)
    if not web_text.strip():
        return []
    base = merge_characters([], find_base_characters(
        work.get("title") or query, web_text, client))
    context = collect_cast_context(sample_text, [char.name for char in base])
    return [
        CastCandidate(name=char.name, aliases=tuple(char.aliases),
                      evidence=tuple(char.evidence), context=tuple(context.get(char.name, [])),
                      role=char.role, source="web")
        for char in base
    ]


def _attribution_names(resolved: ResolvedCast) -> list[str]:
    names: list[str] = []
    for char in resolved.characters:
        for name in (char.candidate_name or char.name, char.name):
            if name and name not in names:
                names.append(name)
    return names


def _char_items(resolved: ResolvedCast) -> list[dict]:
    items: list[dict] = []
    for char in resolved.characters:
        persona = dict(char.persona or {})
        persona.setdefault("role", char.role or "character")
        persona.setdefault("verified_by", char.verified_by or "llm")
        persona["origin"] = "cast"
        items.append({
            "name": char.name,
            "candidate_name": char.candidate_name or char.name,
            "role": char.role,
            "description": char.description,
            "confidence": char.confidence or 0.5,
            "aliases": char.aliases,
            "evidence": char.evidence,
            "persona": persona,
            "verified_by": char.verified_by or "llm",
            "origin": "cast",
        })
    return items


def _state_from_cast(items: list[dict], rows: list[dict],
                     overrides: dict[str, str]) -> _State:
    state = _State(overrides=overrides)
    for item, row in zip(items, rows):
        state.add(item.get("candidate_name") or item["name"], row["id"],
                  item.get("aliases"))
        state.add(item["name"], row["id"], item.get("aliases"))
    return state


def _store_cast(conn, work_id: str, items: list[dict], provider, settings) -> _State:
    db.prune_stale_cast(conn, work_id, [item["name"] for item in items])
    rows = db.insert_characters(conn, work_id, items)
    state = _state_from_cast(items, rows, _overrides(conn, work_id))
    _ensure_voices(conn, work_id, provider, settings)
    return state


# ---------------------------------------------------------------- text-layer path

def _spell_verifier(client, settings):
    """Let the LLM review dictionary spelling proposals: a short list, never the chapter.

    Returns ``None`` when no client is routed or the operator turned it off. Any
    failure inside the call is caught by ``correct_spellings``, which then keeps the
    dictionary's proposals.
    """
    if client is None or not settings.spellcheck_llm:
        return None
    state = {"down": False}

    def verify(items):
        # One failed call means the route is down for this job: don't pay the
        # timeout again for every following chapter.
        if state["down"]:
            return {}
        listing = "\n".join(
            json.dumps({"word": token, "proposed": proposal, "context": context},
                       ensure_ascii=False)
            for token, proposal, context in items)
        messages = [
            {"role": "system", "content": (
                "You review OCR spelling corrections for a book. Each item has a word, "
                "a proposed correction and a context snippet. Reply with one JSON object "
                "mapping each word to the correct replacement, or to null when the word "
                "is already right. Fix only that word: never rewrite the context.")},
            {"role": "user", "content": listing},
        ]
        try:
            reply = client.chat_json(messages, retries=0, timeout=15)
        except Exception:
            state["down"] = True
            raise
        return reply if isinstance(reply, dict) else {}
    return verify


def _ingest_parsed(engine: sa.Engine, settings, work: dict, revision_id: str,
                   parsed: ParsedBook, clients: _Clients, provider) -> None:
    diff_log = DiffLog(settings.home / "logs" / "text-cleanup", revision_id,
                       keep_days=settings.text_cleanup_log_days)
    verifier = _spell_verifier(clients.chapters, settings)
    cleaned_chapters = []
    for chapter in parsed.chapters:
        cleaned = clean_chapter_text(chapter.text)
        spelled = correct_spellings(cleaned.text, verifier=verifier,
                                    language=work["language"])
        diff_log.record(chapter.title, cleaned.notes + spelled.notes)
        cleaned_chapters.append(
            Chapter(title=chapter.title, text=spelled.text, confidence=chapter.confidence,
                    pov_label=chapter.pov_label, part=chapter.part,
                    structure_source=chapter.structure_source))
    if getattr(settings, "llm_chapter_titles", "auto") != "off":
        names = clean_chapter_titles(cleaned_chapters, clients.chapters,
                                     language=work["language"])
        if names:
            cleaned_chapters = apply_chapter_titles(cleaned_chapters, names)
            log.info("chapter titles %s: %d renamed", revision_id, len(names))
    parsed = ParsedBook(title=parsed.title, language=parsed.language,
                        chapters=cleaned_chapters, parser_version=parsed.parser_version,
                        characters=parsed.characters, cover=parsed.cover)
    full_text = "\n\n".join(chapter.text for chapter in parsed.chapters)
    # Cast work reads the body only: a dedication or copyright line must not create,
    # alias or reject a character. Chapters and attribution keep the full text.
    cast_text = _body_text(full_text)
    heuristic = extract_cast(cast_text)
    log.info("parsed %s: %d chapters, %d words, %d heuristic cast candidates",
             revision_id, len(parsed.chapters), parsed.word_count, len(heuristic.names))

    # One verification call for the whole book: dialogue quotes give the model much better
    # evidence than bare mention counts. Any LLM-discovered names from the legacy OCR path
    # are added as candidates and must pass the same strict check.
    initial_genders = infer_genders(full_text, heuristic.names)
    evidence, _ = _units_for(parsed.chapters, heuristic.names, initial_genders)
    if cast_text != full_text:
        evidence = {name: [quote for quote in quotes
                           if _quote_in_source(quote, cast_text)]
                    for name, quotes in evidence.items()}
    candidates = _heuristic_candidates(heuristic, cast_text, evidence, settings)
    if parsed.characters:
        candidates += _llm_candidates(parsed.characters, cast_text, settings)
    resolved = _resolve_cast(settings, clients.cast, _merge_candidates(candidates), cast_text)
    if not resolved.characters and clients.cast is not None:
        web = _web_candidates(work, settings, clients.cast, cast_text)
        if web:
            resolved = _resolve_cast(settings, clients.cast, web, cast_text)

    # Re-attribute dialogue using only accepted names; canonical and candidate forms both
    # resolve to the same character id.
    names = _attribution_names(resolved)
    genders = infer_genders(full_text, names)
    _, per_chapter_units = _units_for(parsed.chapters, names, genders)
    log.info("final cast %s: %d characters, %d rejected",
             revision_id, len(resolved.characters), len(resolved.rejected))
    char_items = _char_items(resolved)

    with engine.begin() as conn:
        # A previous attempt may have died mid-ingest; start from a clean slate.
        db.delete_revision_content(conn, revision_id)
        db.set_revision_status(conn, revision_id, "parsing",
                               word_count=parsed.word_count,
                               text_sha256=sha256_hex(full_text))
        chapter_rows = db.insert_chapters(conn, revision_id, [
            {"title": chapter.title, "text": chapter.text,
             "confidence": chapter.confidence, "pov_label": chapter.pov_label,
             "part": chapter.part, "structure_source": chapter.structure_source}
            for chapter in parsed.chapters
        ])
        state = _store_cast(conn, work["id"], char_items, provider, settings)

    blocks_by_chapter = split_blocks(parsed.chapters)
    try:
        for chapter_row, source_chapter, blocks, units in zip(
                chapter_rows, parsed.chapters, blocks_by_chapter, per_chapter_units):
            aab_jobs.check_cancelled()
            killswitch.ensure_allowed(engine)
            _store_chapter(engine, work, revision_id, chapter_row, source_chapter.text,
                           blocks, units, state, provider, settings, clients)
        cleaned_text = _heal_revision_text(engine, revision_id, work)
        with engine.begin() as conn:
            db.set_revision_minhash(conn, revision_id,
                                    minhash_signature(cleaned_text or full_text))
            db.record_duplicate_candidates(conn, revision_id)
            db.set_revision_status(conn, revision_id, "ready")
            db.set_work_status(conn, work["id"], "ready")
    except Paused:
        # The operator brake is engaged; requeue without marking the book failed.
        raise
    except Exception as exc:
        _fail(engine, revision_id, work["id"], exc)
        raise
    log.info("ready %s: %d segments", revision_id, state.total_segments)


# ---------------------------------------------------------------- scanned path

def _ingest_streamed(engine: sa.Engine, job: dict, settings, work: dict,
                     revision_id: str, source: str, structure: ScannedStructure,
                     clients: _Clients, provider, ocr) -> None:
    titles = [ref.title for ref in structure.refs]
    log.info("structure %s: %d chapters, first at page %d/%d",
             revision_id, len(titles), structure.start_page, structure.total_pages)
    diff_log = DiffLog(settings.home / "logs" / "text-cleanup", revision_id,
                       keep_days=settings.text_cleanup_log_days)
    verifier = _spell_verifier(clients.chapters, settings)

    front_clean = clean_chapter_text(structure.front_text)
    diff_log.record("front matter", front_clean.notes)
    front_cast = extract_cast(front_clean.text)
    front_resolved = _resolve_cast(
        settings, clients.cast,
        _heuristic_candidates(front_cast, front_clean.text, {}, settings),
        front_clean.text)
    char_items = _char_items(front_resolved)
    with engine.begin() as conn:
        db.delete_revision_content(conn, revision_id)
        db.set_revision_status(conn, revision_id, "parsing", word_count=0)
        chapter_rows = db.insert_chapters(conn, revision_id, [
            {"title": title, "text": "", "confidence": 0.9,
             "structure_source": "contents"} for title in titles
        ])
        state = _store_cast(conn, work["id"], char_items, provider, settings)

    rows_by_ordinal = {row["ordinal"]: row for row in chapter_rows}
    full_parts: list[str] = []
    try:
        for chapter in iter_chapters(
                source, settings, structure, ocr_provider=ocr,
                language=work["language"],
                on_progress=lambda done, total: (
                    _progress(engine, job["id"], done, total),
                    killswitch.ensure_allowed(engine))):
            aab_jobs.check_cancelled()
            killswitch.ensure_allowed(engine)
            row = rows_by_ordinal.get(chapter.ordinal)
            if row is None:
                continue
            text = chapter.text
            cleaned = clean_chapter_text(text)
            spelled = correct_spellings(cleaned.text, verifier=verifier,
                                        language=work["language"])
            diff_log.record(chapter.title, cleaned.notes + spelled.notes)
            text = spelled.text
            if not text.strip():
                with engine.begin() as conn:
                    db.update_chapter_word_count(conn, row["id"], 0)
                continue
            full_parts.append(text)
            _grow_cast(engine, work, text, state, settings, clients, provider)
            genders = infer_genders(text, state.speaker_names)
            units = merge_short(analyse_chapter(text, state.speaker_names, genders))
            blocks = split_blocks([Chapter(title=chapter.title, text=text)])[0]
            _store_chapter(engine, work, revision_id, row, text, blocks, units,
                           state, provider, settings, clients)
            log.info("chapter %d/%d ready: %s (%d words)",
                     chapter.ordinal + 1, len(titles), chapter.title, len(text.split()))

        full_text = "\n\n".join(full_parts)
        cleaned_text = _heal_revision_text(engine, revision_id, work)
        final_text = cleaned_text or full_text
        with engine.begin() as conn:
            db.set_revision_status(conn, revision_id, "ready",
                                   word_count=len(final_text.split()),
                                   text_sha256=sha256_hex(final_text))
            db.set_revision_minhash(conn, revision_id, minhash_signature(final_text))
            db.record_duplicate_candidates(conn, revision_id)
            db.set_work_status(conn, work["id"], "ready")
    except Paused:
        raise
    except Exception as exc:
        _fail(engine, revision_id, work["id"], exc)
        raise
    log.info("ready %s: %d chapters, %d segments", revision_id, len(titles),
             state.total_segments)


def _grow_cast(engine: sa.Engine, work: dict, text: str, state: _State, settings,
               clients: _Clients, provider) -> None:
    """Names can first appear in any chapter; verify and add them as we go."""
    text = _body_text(text)
    cast = extract_cast(text)
    new_names = [name for name in cast.names if name.casefold() not in state.name_to_id]
    if not new_names:
        return
    candidates = [
        CastCandidate(
            name=name,
            aliases=tuple(cast.aliases.get(name, [])),
            context=tuple(collect_cast_context(
                text, [name], per_name=getattr(settings, "cast_context_snippets", 2)
            ).get(name, [])),
            role=cast.roles.get(name),
            score=cast.scores.get(name, 0.0),
            speech_hits=cast.speech_hits.get(name, 0),
        )
        for name in new_names
    ]
    resolved = _resolve_cast(settings, clients.cast, candidates, text)
    if not resolved.characters:
        return
    char_items = _char_items(resolved)
    with engine.begin() as conn:
        rows = db.insert_characters(conn, work["id"], char_items)
        for item, row in zip(char_items, rows):
            state.add(item.get("candidate_name") or item["name"], row["id"],
                      item.get("aliases"))
            state.add(item["name"], row["id"], item.get("aliases"))
        _ensure_voices(conn, work["id"], provider, settings)
    log.info("cast grew by %d in chapter text (%d rejected)",
             len(resolved.characters), len(resolved.rejected))


# ---------------------------------------------------------------- shared chapter store

def _store_chapter(engine: sa.Engine, work: dict, revision_id: str, chapter_row: dict,
                   text: str, blocks, units: list[Unit], state: _State,
                   provider, settings, clients: _Clients) -> None:
    # One transaction per chapter keeps SQLite's write lock to milliseconds, so the API
    # stays responsive and a finished chapter is usable before the rest of the book.
    with engine.begin() as conn:
        db.insert_blocks(conn, chapter_row["id"],
                         [{"kind": kind, "text": block} for kind, block in blocks])

        segments = _segments(units, state.name_to_id, provider.max_chars_per_line,
                             work["language"])
        _apply_corrections(conn, work, segments, state, provider, settings)
        db.insert_segments(conn, revision_id, chapter_row["id"], segments)

        db.record_scenes(conn, revision_id, chapter_row["id"], extract_scenes(blocks))
        summary = extract_summary(text)
        if summary:
            db.record_chapter_summaries(conn, revision_id,
                                        [{"chapter_id": chapter_row["id"],
                                          "text": summary}])
        db.update_chapter_word_count(conn, chapter_row["id"], len(text.split()))
        _ensure_voices(conn, work["id"], provider, settings)
    state.total_segments += len(segments)


def _units_for(chapters, names: list[str], genders) -> tuple[dict, list[list[Unit]]]:
    evidence: dict[str, list[str]] = {}
    per_chapter: list[list[Unit]] = []
    for chapter in chapters:
        units = merge_short(analyse_chapter(chapter.text, names, genders))
        per_chapter.append(units)
        for unit in units:
            if unit.kind == "dialogue" and unit.speaker:
                items = evidence.setdefault(unit.speaker, [])
                if len(items) < EVIDENCE_LIMIT and unit.text.strip():
                    items.append(unit.text.strip())
    return evidence, per_chapter


def _overrides(conn, work_id: str) -> dict[str, str]:
    corrections = db.list_dialogue_corrections(conn, work_id=work_id)
    return {c["segment_text_hash"]: c["speaker_name"] for c in corrections}


def _apply_corrections(conn, work: dict, segments: list[dict], state: _State,
                       provider, settings=None) -> None:
    added = False
    for segment in segments:
        name = state.overrides.get(sha256_hex(segment["text"]))
        if name and segment["kind"] == "dialogue":
            key = name.casefold()
            if key not in state.name_to_id:
                new_chars = db.insert_characters(
                    conn, work["id"], [{"name": name, "role": "character",
                                        "persona": {"origin": "manual",
                                                    "verified_by": "correction"}}])
                for row in new_chars:
                    state.add(name, row["id"])
                added = added or bool(new_chars)
            segment["speaker_kind"] = "character"
            segment["character_id"] = state.name_to_id[key]
            segment["attribution_state"] = "certain"
            segment["attribution_source"] = "manual"
    if added:
        traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
        persona_voices = bool(getattr(settings, "persona_voices", True)) if settings else True
        db.ensure_voices(conn, work["id"], provider.model_id, provider.presets,
                         voice_traits=traits, persona_voices=persona_voices,
                         language=work.get("language"))


def _progress(engine: sa.Engine, job_id: str, done, total) -> None:
    try:
        with engine.begin() as conn:
            db.update_progress(conn, job_id, done, total)
    except Exception as exc:  # progress must never break an ingest
        log.debug("could not update job progress: %s", exc)


def _fail(engine: sa.Engine, revision_id: str, work_id: str, exc: Exception) -> None:
    # Never leave half a book behind: a retry must start clean.
    with engine.begin() as conn:
        db.delete_revision_content(conn, revision_id)
        db.set_revision_status(conn, revision_id, "failed", error=str(exc))
        db.set_work_status(conn, work_id, "failed")


def _segments(units: list[Unit], name_to_id: dict[str, str], max_chars: int,
              language: str) -> list[dict]:
    out: list[dict] = []
    for unit_index, unit in enumerate(units):
        chunks = split_for_tts(unit.text, max_chars)
        key = (unit.speaker or "").casefold()
        unattributed = unit.speaker is None or key not in name_to_id
        deterministic_character_id = None if unattributed else name_to_id[key]
        for index, chunk in enumerate(chunks):
            out.append({
                "kind": "heading" if unit.kind == "heading" else unit.kind,
                "text": chunk,
                "phon": speakable(chunk),
                "language": detect_segment_language(chunk, language),
                "speaker_kind": "unattributed" if unattributed else "character",
                "character_id": deterministic_character_id,
                "fallback_character_id": deterministic_character_id,
                "source_unit_ordinal": unit_index,
                "paragraph_ordinal": unit.paragraph,
                "gap_after_ms": unit.gap_after_ms if index == len(chunks) - 1 else 60,
                "emotion": unit.emotion,
                "intensity": unit.intensity,
                "pace": unit.pace,
                "confidence": unit.confidence,
                "source": unit.method,
                "attribution_state": dialogue_certainty(unit),
                "attribution_source": "none" if unattributed else "heuristic",
            })
    return out


def _heal_revision_text(engine: sa.Engine, revision_id: str, work: dict) -> str:
    """Strip learned OCR furniture and re-detect language after segments are stored.

    Cleaning needs the whole book to separate a running head from a real sentence, so
    it runs once per revision instead of per chapter. Updated hashes keep the stored
    segment metadata aligned with the text the TTS will actually read.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(db.narration_segments.c.id, db.narration_segments.c.text,
                      db.narration_segments.c.language)
            .select_from(db.narration_segments.join(
                db.chapters, db.chapters.c.id == db.narration_segments.c.chapter_id))
            .where(db.narration_segments.c.revision_id == revision_id)
            .order_by(db.chapters.c.ordinal, db.narration_segments.c.ordinal)
        ).mappings().all()
    cleaned = clean_ocr_texts([row["text"] for row in rows])
    chapter_language = detect_document_language("\n".join(cleaned), work["language"])
    changes = []
    for row, text in zip(rows, cleaned):
        language = detect_segment_language(text, chapter_language)
        if text == row["text"] and language == row["language"]:
            continue
        changes.append((row["id"], text, sha256_hex(text),
                        sha256_hex(speakable(text)), len(text), language))
    if changes:
        with engine.begin() as conn:
            for segment_id, text, text_hash, phon_hash, char_count, language in changes:
                conn.execute(sa.update(db.narration_segments)
                             .where(db.narration_segments.c.id == segment_id)
                             .values(text=text, text_hash=text_hash,
                                     phon_hash=phon_hash, char_count=char_count,
                                     language=language))
        log.info("text %s: %d segment(s) cleaned/relabelled", revision_id, len(changes))
    return "\n".join(cleaned)
