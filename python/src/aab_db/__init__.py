"""Engine, schema creation and every SQL statement in the system.

Application code calls these functions; nothing else writes SQL.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Sequence

import sqlalchemy as sa
from sqlalchemy import delete, func, insert, select, update

from aab_core import (Conflict, InvalidInput, NotFound, current_request_context,
                      new_id, sha256_hex, utcnow)
from aab_core.minhash import signature_similarity

from .models import (
    admin_audit, assets, audio_renders, blocks, bookmarks, budgets,
    chapter_attributions, chapter_narration_voices, chapter_summaries,
    catalogue_connectors, chapters, characters, dialogue_attribution_proposals_v7,
    dialogue_attributions_v7, dialogue_corrections,
    duplicate_candidates, editions, feature_flags, hidden_works, jobs, job_events,
    library_entries, llm_providers, llm_routes, metadata, narration_overrides, narration_segments,
    performance_directives,
    playback_progress, render_claims, render_sets, revisions, scenes, series,
    series_characters, sessions, spend_records, tts_providers, tts_routes, uploads,
    user_llm_config, user_narration_overrides, users, voice_profiles, works,
)

__all__ = ["make_engine", "init_db", "metadata"]

log = logging.getLogger("aab.db")


def make_engine(url: str) -> sa.Engine:
    kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = sa.create_engine(url, **kwargs)
    if engine.dialect.name == "sqlite":
        @sa.event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - driver hook
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            # API and worker write the same file. Wait rather than failing fast when the
            # other process holds the write lock (large ingests can take a few seconds).
            cur.execute("PRAGMA busy_timeout=30000")
            # WAL + NORMAL is durable across process crashes and much cheaper per commit.
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()
    return engine


_SIMPLE_DEFAULT_RE = re.compile(r"^-?\d+(\.\d+)?$|^'.*'$|^(true|false|null)$", re.I)


# One schema initialisation at a time across processes. The API and worker start
# together and both call init_db; without the lock their CREATE TABLE / ALTER TABLE
# race on PostgreSQL's system catalogs ("duplicate key ... pg_type_typname_nsp_index").
_INIT_LOCK_KEY = 0x414142  # arbitrary constant shared by every AAB process


def init_db(engine: sa.Engine) -> None:
    if engine.dialect.name != "postgresql":
        _init_schema(engine)
        return
    # Session-level advisory lock: it is released by the explicit unlock below, and
    # automatically if this process dies, so a crashed startup never wedges the next one.
    with engine.connect() as lock:
        lock.execute(sa.text("SELECT pg_advisory_lock(:key)"), {"key": _INIT_LOCK_KEY})
        try:
            _init_schema(engine)
        finally:
            lock.execute(sa.text("SELECT pg_advisory_unlock(:key)"),
                         {"key": _INIT_LOCK_KEY})


def _init_schema(engine: sa.Engine) -> None:
    metadata.create_all(engine)
    _migrate_voice_hash(engine)
    added = _migrate_additive(engine)
    _migrate_v7_segment_metadata(engine, added)
    _migrate_legacy_voice_state(engine)
    _migrate_attribution(engine)


def _migrate_additive(engine: sa.Engine) -> list[tuple[str, str]]:
    """``create_all`` never alters existing tables; add columns introduced after launch.

    Only plain columns — nullable or with a simple server default — are carried, which
    covers every schema change so far. Works identically on SQLite and PostgreSQL, so the
    run-default database upgrades itself in place. Returns the ``(table, column)`` pairs
    that were added so callers can backfill only newly introduced metadata without
    rebaselining operator edits on every startup.
    """
    inspector = sa.inspect(engine)
    table_names = set(inspector.get_table_names())
    preparer = engine.dialect.identifier_preparer
    added: list[tuple[str, str]] = []
    with engine.begin() as conn:
        for table in metadata.sorted_tables:
            if table.name not in table_names:
                continue
            existing = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                parts = [preparer.quote(column.name),
                         column.type.compile(engine.dialect)]
                if column.server_default is not None:
                    arg = column.server_default.arg
                    default = getattr(arg, "text", None) or str(arg)
                    if not _SIMPLE_DEFAULT_RE.fullmatch(default):
                        default = "'" + default.replace("'", "''") + "'"
                    parts.append(f"DEFAULT {default}")
                conn.execute(sa.text(
                    f"ALTER TABLE {preparer.quote(table.name)} ADD COLUMN "
                    + " ".join(parts)))
                added.append((table.name, column.name))
    return added


def _migrate_v7_segment_metadata(engine: sa.Engine,
                                 added: Sequence[tuple[str, str]]) -> None:
    """Backfill grouping/baseline metadata only for columns added on this startup.

    Existing rows did not have per-unit grouping or a preserved deterministic baseline, so
    approximate them from the segment ordinal and current character. Running this on every
    upgrade would overwrite a baseline after attribution, so it is keyed to newly added
    columns only.
    """
    added_set = set(added)
    if not any(table == "narration_segments" for table, _column in added_set):
        return
    with engine.begin() as conn:
        if ("narration_segments", "source_unit_ordinal") in added_set:
            conn.execute(sa.text(
                "UPDATE narration_segments SET source_unit_ordinal = ordinal "
                "WHERE source_unit_ordinal IS NULL"))
        if ("narration_segments", "paragraph_ordinal") in added_set:
            conn.execute(sa.text(
                "UPDATE narration_segments SET paragraph_ordinal = ordinal "
                "WHERE paragraph_ordinal IS NULL"))
        if ("narration_segments", "fallback_character_id") in added_set:
            conn.execute(sa.text(
                "UPDATE narration_segments SET fallback_character_id = character_id "
                "WHERE fallback_character_id IS NULL"))


def _migrate_voice_hash(engine: sa.Engine) -> None:
    """Rename the legacy voice hash column before additive migration sees it."""
    inspector = sa.inspect(engine)
    if "render_sets" not in set(inspector.get_table_names()):
        return
    columns = {column["name"] for column in inspector.get_columns("render_sets")}
    preparer = engine.dialect.identifier_preparer
    table = preparer.quote("render_sets")
    with engine.begin() as conn:
        if "voice_hash" not in columns and "narrator_hash" in columns:
            conn.execute(sa.text(
                f"ALTER TABLE {table} RENAME COLUMN "
                f"{preparer.quote('narrator_hash')} TO {preparer.quote('voice_hash')}"))
            # Old hashes describe a deleted decision layer; no chapter is stale.
            conn.execute(sa.text(f"UPDATE {table} SET voice_hash = NULL"))
        elif "voice_hash" in columns and "narrator_hash" in columns:
            try:
                conn.execute(sa.text(
                    f"ALTER TABLE {table} DROP COLUMN {preparer.quote('narrator_hash')}"))
            except sa.exc.SQLAlchemyError:  # pragma: no cover - older SQLite
                log.debug("could not drop narrator_hash column", exc_info=True)


def _migrate_legacy_voice_state(engine: sa.Engine) -> None:
    """Drop the legacy decision table and normalise segment attribution values."""
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "chapter_narrators" in tables:
            conn.execute(sa.text("DROP TABLE chapter_narrators"))
        if "narration_segments" in tables:
            conn.execute(sa.text(
                "UPDATE narration_segments SET speaker_kind = 'unattributed' "
                "WHERE speaker_kind = 'narrator'"))
        if "llm_routes" in tables:
            conn.execute(sa.text("DELETE FROM llm_routes WHERE task = 'narrator'"))


def _migrate_attribution(engine: sa.Engine) -> None:
    """Backfill attribution provenance and give existing installs an attribution route.

    ``seed_llm_config`` only runs on an empty provider table, so without this an upgraded
    deployment would have no ``attribution`` route and the pass would silently skip.
    """
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "narration_segments" in tables:
            columns = {c["name"] for c in inspector.get_columns("narration_segments")}
            if "attribution_source" in columns:
                conn.execute(sa.text(
                    "UPDATE narration_segments SET attribution_source = "
                    "CASE WHEN character_id IS NULL THEN 'none' ELSE 'heuristic' END "
                    "WHERE attribution_source IS NULL"))
        if "llm_routes" not in tables:
            return
        exists = conn.execute(select(llm_routes.c.task).where(
            llm_routes.c.task == "attribution")).first()
        if exists:
            return
        cast = conn.execute(select(llm_routes).where(
            llm_routes.c.task == "cast")).mappings().first()
        if cast:
            conn.execute(insert(llm_routes).values(
                task="attribution", provider_id=cast["provider_id"],
                model=cast["model"], fallback_provider_id=cast["fallback_provider_id"],
                updated_at=utcnow()))


# ---------------------------------------------------------------- works / revisions

def create_work(conn, *, title: str, author: str | None, language: str,
                rights_basis: str, description: str | None = None,
                cover_url: str | None = None,
                owner_id: str | None = None,
                series_id: str | None = None,
                series_position: int | None = None) -> dict:
    wid = new_id("bk")
    conn.execute(insert(works).values(
        id=wid, title=title, author=author, language=language,
        rights_basis=rights_basis, description=description, cover_url=cover_url,
        shareable=rights_basis.startswith("public_domain"),
        owner_id=owner_id, status="new", created_at=utcnow(),
        series_id=series_id, series_position=series_position,
    ))
    return get_work(conn, wid)


# ---------------------------------------------------------------- series

def _series_key(name: str) -> str:
    """Case- and punctuation-insensitive key used to match a name across books."""
    return " ".join(re.sub(r"[^0-9a-z]+", " ", (name or "").casefold()).split())


def get_series(conn, series_id: str) -> dict:
    row = conn.execute(
        select(series).where(series.c.id == series_id)).mappings().first()
    if not row:
        raise NotFound("series not found")
    return dict(row)


def get_or_create_series(conn, *, title: str, author: str | None = None) -> dict:
    title = (title or "").strip()
    if not title:
        raise InvalidInput("series title is required")
    author = (author or "").strip() or None
    query = select(series).where(series.c.title == title)
    query = query.where(series.c.author == author) if author is not None \
        else query.where(series.c.author.is_(None))
    row = conn.execute(query).mappings().first()
    if row:
        return dict(row)
    sid = new_id("sr")
    try:
        with conn.begin_nested():
            conn.execute(insert(series).values(
                id=sid, title=title, author=author, created_at=utcnow()))
    except sa.exc.IntegrityError:  # pragma: no cover - concurrent import
        row = conn.execute(
            select(series).where(series.c.title == title,
                                 series.c.author == author)).mappings().first()
        if row is not None:
            return dict(row)
        raise
    return get_series(conn, sid)


def list_series(conn) -> list[dict]:
    works_count = (
        select(works.c.series_id, func.count().label("works"))
        .where(works.c.series_id.is_not(None))
        .group_by(works.c.series_id).subquery()
    )
    character_count = (
        select(series_characters.c.series_id, func.count().label("characters"))
        .group_by(series_characters.c.series_id).subquery()
    )
    rows = conn.execute(
        select(series,
               func.coalesce(works_count.c.works, 0).label("works"),
               func.coalesce(character_count.c.characters, 0).label("characters"))
        .join(works_count, works_count.c.series_id == series.c.id, isouter=True)
        .join(character_count, character_count.c.series_id == series.c.id, isouter=True)
        .order_by(series.c.title)
    ).mappings().all()
    return [dict(row) for row in rows]


def linked_works(conn, series_id: str) -> list[dict]:
    get_series(conn, series_id)
    rows = conn.execute(
        select(works.c.id, works.c.title, works.c.author, works.c.series_position)
        .where(works.c.series_id == series_id)
        .order_by(works.c.series_position.is_(None), works.c.series_position,
                  works.c.title)
    ).mappings().all()
    return [dict(row) for row in rows]


def list_series_characters(conn, series_id: str) -> list[dict]:
    get_series(conn, series_id)
    rows = conn.execute(
        select(series_characters)
        .where(series_characters.c.series_id == series_id)
        .order_by(series_characters.c.canonical_name)
    ).mappings().all()
    return [dict(row) for row in rows]


def merge_series_characters(conn, source_id: str, target_id: str) -> dict:
    """Fold one series identity into another after an operator confirms they are the same.

    Every book row linked to the source now points at the target. Aliases are unioned so
    later books still match either spelling. If the target had no voice yet, the source's
    binding is adopted (first-cast book wins).
    """
    if source_id == target_id:
        raise InvalidInput("cannot merge a series character into itself")
    source = conn.execute(
        select(series_characters).where(series_characters.c.id == source_id)
    ).mappings().first()
    target = conn.execute(
        select(series_characters).where(series_characters.c.id == target_id)
    ).mappings().first()
    if not source or not target:
        raise NotFound("series character not found")
    if source["series_id"] != target["series_id"]:
        raise InvalidInput("series characters belong to different series")
    aliases = list(dict.fromkeys([
        *(target["aliases"] or []),
        *(source["aliases"] or []),
        source["canonical_name"],
    ]))
    values: dict[str, Any] = {"aliases": aliases}
    if not target["preset_id"] and source["preset_id"]:
        values.update(preset_id=source["preset_id"],
                      model_family=source["model_family"],
                      params=source["params"] or {},
                      persona=source["persona"] or {},
                      locked=source["locked"])
    conn.execute(update(series_characters).where(series_characters.c.id == target_id)
                 .values(**values))
    conn.execute(update(characters)
                 .where(characters.c.series_character_id == source_id)
                 .values(series_character_id=target_id))
    conn.execute(delete(series_characters).where(series_characters.c.id == source_id))
    return get_series(conn, target["series_id"])


def set_work_series(conn, work_id: str, series_id: str | None,
                    position: int | None = None) -> dict:
    """Link or unlink a work and re-match its cast against the series registry."""
    get_work(conn, work_id)
    if series_id is not None:
        get_series(conn, series_id)
    conn.execute(update(works).where(works.c.id == work_id).values(
        series_id=series_id, series_position=position))
    if series_id is not None:
        attach_series_characters(conn, work_id)
    else:
        # Standalone again: stop inheriting a voice from the old series.
        conn.execute(update(characters)
                     .where(characters.c.work_id == work_id,
                            characters.c.series_character_id.is_not(None))
                     .values(series_character_id=None))
    return get_work(conn, work_id)


def attach_series_characters(conn, work_id: str) -> int:
    """Match this book's cast to series identities, creating missing ones.

    Matching is exact on a normalised canonical name or any recorded alias. A match
    links the book row to the existing series identity so ``ensure_voices`` can reuse
    the voice bound by an earlier book. New identities start without a preset; the
    first render binds one.
    """
    work = get_work(conn, work_id)
    series_id = work.get("series_id")
    if not series_id:
        return 0
    known = conn.execute(
        select(series_characters).where(series_characters.c.series_id == series_id)
    ).mappings().all()
    by_key: dict[str, dict] = {}
    for row in known:
        by_key.setdefault(_series_key(row["canonical_name"]), dict(row))
        for alias in row["aliases"] or []:
            by_key.setdefault(_series_key(str(alias)), dict(row))
    linked = 0
    rows = conn.execute(
        select(characters).where(characters.c.work_id == work_id,
                                 characters.c.status != "stale")
    ).mappings().all()
    for character in rows:
        names = [character["canonical_name"], *(character["aliases"] or [])]
        match = next((by_key[key] for key in map(_series_key, names) if key in by_key),
                     None)
        if match is None:
            sid = new_id("sc")
            values = {
                "id": sid, "series_id": series_id,
                "canonical_name": character["canonical_name"],
                "aliases": character["aliases"] or [],
                "params": {}, "persona": character["persona"] or {},
                "locked": False, "created_at": utcnow(),
            }
            try:
                with conn.begin_nested():
                    conn.execute(insert(series_characters).values(**values))
            except sa.exc.IntegrityError:  # pragma: no cover - concurrent match
                continue
            match = values
            by_key[_series_key(character["canonical_name"])] = match
        conn.execute(update(characters).where(characters.c.id == character["id"])
                     .values(series_character_id=match["id"]))
        linked += 1
    return linked


def set_work_cover(conn, work_id: str, cover_url: str | None) -> None:
    """Point a work at its locally cached cover (or clear it)."""
    conn.execute(update(works).where(works.c.id == work_id)
                 .values(cover_url=cover_url))


def get_work(conn, work_id: str) -> dict:
    row = conn.execute(
        select(works, series.c.title.label("series_title"))
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .where(works.c.id == work_id)
    ).mappings().first()
    if not row:
        raise NotFound("work not found")
    return dict(row)


def list_works(conn, *, shareable_only: bool = False,
               owner_id: str | None = None,
               hidden_for_user_id: str | None = None) -> list[dict]:
    """Catalogue rows. ``owner_id`` widens the filter: shareable works plus the caller's own.

    ``hidden_for_user_id`` removes works that user removed from their own view; it never
    affects what other users or the operator see.
    """
    chapter_count = (
        select(chapters.c.revision_id, func.count().label("n"))
        .group_by(chapters.c.revision_id).subquery()
    )
    query = (
        select(
            works,
            series.c.title.label("series_title"),
            func.coalesce(func.max(chapter_count.c.n), 0).label("chapters"),
            func.coalesce(func.max(revisions.c.word_count), 0).label("word_count"),
        )
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .join(revisions, revisions.c.work_id == works.c.id, isouter=True)
        .join(chapter_count, chapter_count.c.revision_id == revisions.c.id, isouter=True)
        .group_by(works.c.id, series.c.title)
        .order_by(works.c.created_at.desc())
    )
    if shareable_only:
        if owner_id:
            query = query.where(sa.or_(works.c.shareable.is_(True),
                                       works.c.owner_id == owner_id))
        else:
            query = query.where(works.c.shareable.is_(True))
    if hidden_for_user_id:
        hidden = (select(hidden_works.c.work_id)
                  .where(hidden_works.c.user_id == hidden_for_user_id))
        query = query.where(~works.c.id.in_(hidden))
    rows = conn.execute(query).mappings().all()
    return [dict(r) for r in rows]


def create_revision(conn, *, work_id: str, source_path: str, language: str,
                    rights_basis: str = "unknown", territories=None,
                    source: str = "upload", external_id: str | None = None) -> dict:
    rid = new_id("rev")
    eid = new_id("ed")
    conn.execute(insert(editions).values(
        id=eid, work_id=work_id, source=source, external_id=external_id,
        language=language, rights_basis=rights_basis, territories=territories))
    conn.execute(insert(revisions).values(
        id=rid, work_id=work_id, edition_id=eid, source_path=source_path,
        language=language, status="pending", created_at=utcnow(),
    ))
    return get_revision(conn, rid)


def get_revision(conn, revision_id: str) -> dict:
    row = conn.execute(
        select(revisions).where(revisions.c.id == revision_id)).mappings().first()
    if not row:
        raise NotFound("revision not found")
    return dict(row)


def set_revision_status(conn, revision_id: str, status: str,
                        *, word_count: int | None = None,
                        text_sha256: str | None = None,
                        error: str | None = None) -> None:
    values: dict[str, Any] = {"status": status, "error": error}
    if word_count is not None:
        values["word_count"] = word_count
    if text_sha256 is not None:
        values["text_sha256"] = text_sha256
    conn.execute(update(revisions).where(revisions.c.id == revision_id).values(**values))


def active_revision(conn, work_id: str) -> dict | None:
    row = conn.execute(
        select(revisions).where(revisions.c.work_id == work_id, revisions.c.status == "ready")
        .order_by(revisions.c.created_at.desc()).limit(1)
    ).mappings().first()
    return dict(row) if row else None


def get_revision_by_work(conn, work_id: str, status: str = "pending") -> dict | None:
    """The latest revision of a work in the given state (the presign-upload revision)."""
    row = conn.execute(
        select(revisions).where(revisions.c.work_id == work_id,
                               revisions.c.status == status)
        .order_by(revisions.c.created_at.desc()).limit(1)).mappings().first()
    return dict(row) if row else None


def latest_revision(conn, work_id: str) -> dict | None:
    """Newest revision regardless of status (used to surface ingest failures)."""
    row = conn.execute(
        select(revisions).where(revisions.c.work_id == work_id)
        .order_by(revisions.c.created_at.desc()).limit(1)).mappings().first()
    return dict(row) if row else None


# ---------------------------------------------------------------- structure

def insert_chapters(conn, revision_id: str, items: Sequence[dict]) -> list[dict]:
    out = []
    for ordinal, item in enumerate(items):
        cid = new_id("ch")
        conn.execute(insert(chapters).values(
            id=cid, revision_id=revision_id, ordinal=ordinal, title=item["title"],
            char_start=item.get("char_start", 0), char_end=item.get("char_end", 0),
            word_count=len(item["text"].split()),
            confidence=item.get("confidence", 0.5),
            pov_label=item.get("pov_label"),
            part=item.get("part"),
            structure_source=item.get("structure_source"),
        ))
        out.append({**item, "id": cid, "ordinal": ordinal})
    return out


def insert_blocks(conn, chapter_id: str, items: Sequence[dict]) -> list[dict]:
    out = []
    for ordinal, item in enumerate(items):
        bid = new_id("blk")
        conn.execute(insert(blocks).values(
            id=bid, chapter_id=chapter_id, ordinal=ordinal, kind=item["kind"],
            text=item["text"], text_hash=sha256_hex(item["text"]),
        ))
        out.append({**item, "id": bid, "ordinal": ordinal})
    return out


def _character_persona(item: dict) -> dict:
    """Normalise persona metadata for both verified cast rows and manual additions."""
    persona = {
        "role": item.get("role") or "character",
        "gender_presentation": "unknown",
        "gender_confidence": 0.0,
        "age_band": "adult",
        "accent_hint": "unknown",
        "notes": [],
        "verified_by": item.get("verified_by", "heuristic"),
        "origin": item.get("origin", "cast"),
    }
    persona.update(item.get("persona") or {})
    return persona


def insert_characters(conn, work_id: str, items: Sequence[dict]) -> list[dict]:
    """Insert or refresh cast rows, reactivating a previously pruned stale row.

    Auto-discovered rows are refreshed when the verified persona/evidence changes, so a
    re-ingest can upgrade old heuristic voices. Manual rows are never touched.
    """
    names = list(dict.fromkeys(item["name"] for item in items if item.get("name")))
    existing: dict[str, dict] = {}
    if names:
        rows = conn.execute(
            select(characters).where(
                characters.c.work_id == work_id,
                characters.c.canonical_name.in_(names),
            )
        ).mappings().all()
        existing = {row["canonical_name"]: dict(row) for row in rows}

    out: list[dict] = []
    for item in items:
        name = item["name"]
        persona = _character_persona(item)
        values = {
            "role": item.get("role"),
            "description": item.get("description"),
            "confidence": item.get("confidence", 0.0),
            "aliases": item.get("aliases"),
            "evidence": item.get("evidence"),
            "persona": persona,
        }
        row = existing.get(name)
        if row is not None:
            origin = (row["persona"] or {}).get("origin", "cast")
            changed = origin == "cast" and (
                row["status"] == "stale"
                or row["persona"] != persona
                or row["role"] != values["role"]
                or row["description"] != values["description"]
                or row["confidence"] != values["confidence"]
                or row["aliases"] != values["aliases"]
                or row["evidence"] != values["evidence"]
            )
            if changed:
                with conn.begin_nested():
                    conn.execute(update(characters).where(characters.c.id == row["id"])
                                 .values(**values, status="auto"))
            out.append({**item, **values, "id": row["id"]})
            continue
        cid = new_id("chr")
        try:
            with conn.begin_nested():
                conn.execute(insert(characters).values(
                    id=cid, work_id=work_id, canonical_name=name, status="auto", **values))
        except sa.exc.IntegrityError:
            # Another writer inserted the same name first; return the existing row.
            row = conn.execute(
                select(characters).where(
                    characters.c.work_id == work_id,
                    characters.c.canonical_name == name,
                )
            ).mappings().first()
            if row is not None:
                out.append({**item, **values, "id": row["id"]})
            continue
        out.append({**item, **values, "id": cid})
    if out:
        # A book linked to a series gets its identities (and therefore its future
        # voices) matched as soon as its cast exists.
        attach_series_characters(conn, work_id)
    return out


def prune_stale_cast(conn, work_id: str, keep_names: Sequence[str]) -> int:
    """Drop voice profiles for auto-discovered characters no longer in the final cast.

    Manual characters (``persona.origin == 'manual'``) are never pruned. Character rows are
    kept but marked ``stale`` so old revision segments keep a valid foreign key; a later
    ingest that rediscovers the name reactivates the same row.
    """
    keep = {name.casefold() for name in keep_names if name}
    rows = conn.execute(
        select(characters).where(characters.c.work_id == work_id)
    ).mappings().all()
    stale: list[str] = []
    for row in rows:
        persona = row["persona"] or {}
        if (persona.get("origin", "cast") == "cast"
                and row["canonical_name"].casefold() not in keep):
            stale.append(row["id"])
    if not stale:
        return 0
    conn.execute(update(characters).where(characters.c.id.in_(stale))
                 .values(status="stale"))
    conn.execute(delete(voice_profiles).where(voice_profiles.c.character_id.in_(stale)))
    return len(stale)


def insert_segments(conn, revision_id: str, chapter_id: str,
                    items: Sequence[dict]) -> list[dict]:
    out = []
    for ordinal, item in enumerate(items):
        sid = new_id("sg")
        conn.execute(insert(narration_segments).values(
            id=sid, revision_id=revision_id, chapter_id=chapter_id, ordinal=ordinal,
            kind=item["kind"], text=item["text"],
            text_hash=sha256_hex(item["text"]), phon_hash=sha256_hex(item["phon"]),
            language=item.get("language", "en"), speaker_kind=item["speaker_kind"],
            character_id=item.get("character_id"), char_count=len(item["text"]),
            gap_after_ms=item.get("gap_after_ms", 120),
            attribution_state=item.get("attribution_state"),
            attribution_source=item.get("attribution_source"),
            source_unit_ordinal=item.get("source_unit_ordinal", ordinal),
            paragraph_ordinal=item.get("paragraph_ordinal", ordinal),
            fallback_character_id=item.get("fallback_character_id",
                                            item.get("character_id")),
        ))
        conn.execute(insert(performance_directives).values(
            segment_id=sid, emotion=item.get("emotion", "neutral"),
            intensity=item.get("intensity", 1), pace=item.get("pace", "normal"),
            style=item.get("style", "plain"), source=item.get("source", "rules"),
            confidence=item.get("confidence", 1.0),
        ))
        out.append({**item, "id": sid, "ordinal": ordinal})
    return out


def delete_revision_content(conn, revision_id: str) -> None:
    """Delete everything an ingest derives for a revision.

    Used to recover from an interrupted or failed ingest (and to make a retry start
    clean). Only content that exists before any render is removed; a revision that is
    already ``ready`` is not reprocessed, so renders are never invalidated here.
    """
    segment_ids = select(narration_segments.c.id).where(
        narration_segments.c.revision_id == revision_id)
    conn.execute(delete(performance_directives).where(
        performance_directives.c.segment_id.in_(segment_ids)))
    conn.execute(delete(narration_segments).where(
        narration_segments.c.revision_id == revision_id))
    chapter_ids = select(chapters.c.id).where(chapters.c.revision_id == revision_id)
    conn.execute(delete(dialogue_attribution_proposals_v7).where(
        dialogue_attribution_proposals_v7.c.chapter_id.in_(chapter_ids)))
    conn.execute(delete(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id.in_(chapter_ids)))
    conn.execute(delete(blocks).where(blocks.c.chapter_id.in_(chapter_ids)))
    conn.execute(delete(scenes).where(scenes.c.revision_id == revision_id))
    conn.execute(delete(chapter_summaries).where(
        chapter_summaries.c.revision_id == revision_id))
    conn.execute(delete(chapters).where(chapters.c.revision_id == revision_id))
    conn.execute(delete(duplicate_candidates).where(
        sa.or_(duplicate_candidates.c.revision_id == revision_id,
               duplicate_candidates.c.candidate_id == revision_id)))


def get_chapter(conn, chapter_id: str) -> dict:
    row = conn.execute(select(chapters).where(chapters.c.id == chapter_id)).mappings().first()
    if not row:
        raise NotFound("chapter not found")
    return dict(row)


def list_chapters(conn, work_id: str) -> list[dict]:
    rev = active_revision(conn, work_id)
    if not rev:
        return []
    rows = conn.execute(
        select(chapters).where(chapters.c.revision_id == rev["id"])
        .order_by(chapters.c.ordinal)
    ).mappings().all()
    return [dict(r) for r in rows]


def list_chapters_for_revision(conn, revision_id: str) -> list[dict]:
    """Chapters of a specific revision, including one still being ingested."""
    rows = conn.execute(
        select(chapters).where(chapters.c.revision_id == revision_id)
        .order_by(chapters.c.ordinal)
    ).mappings().all()
    return [dict(r) for r in rows]


def chapter_segment_counts(conn, revision_id: str) -> dict[str, int]:
    """Segment count per chapter: zero means the chapter body is not ingested yet."""
    rows = conn.execute(
        select(narration_segments.c.chapter_id, func.count())
        .where(narration_segments.c.revision_id == revision_id)
        .group_by(narration_segments.c.chapter_id)
    ).all()
    return {chapter_id: int(count) for chapter_id, count in rows}


def chapter_narration_counts(conn, revision_id: str) -> dict[str, int]:
    """Segments that actually carry narration, per chapter.

    A dialogue-only chapter can have many segments and still have no narration to
    attribute; only ``kind='narration'`` segments carry the chapter's narrative voice.
    """
    rows = conn.execute(
        select(narration_segments.c.chapter_id, func.count())
        .where(narration_segments.c.revision_id == revision_id,
               narration_segments.c.kind == "narration")
        .group_by(narration_segments.c.chapter_id)
    ).all()
    return {chapter_id: int(count) for chapter_id, count in rows}


def chapter_segment_count(conn, chapter_id: str) -> int:
    return int(conn.execute(
        select(func.count()).select_from(narration_segments)
        .where(narration_segments.c.chapter_id == chapter_id)).scalar_one())


# ---------------------------------------------------------------- bookbrain (Phase 3)

def list_characters(conn, work_id: str | None = None, *, include_stale: bool = False) -> list[dict]:
    query = select(characters)
    if work_id:
        query = query.where(characters.c.work_id == work_id)
    if not include_stale:
        query = query.where(characters.c.status != "stale")
    rows = conn.execute(query.order_by(characters.c.canonical_name)).mappings().all()
    return [{**dict(row), "name": row["canonical_name"]} for row in rows]


# ---------------------------------------------------------------- narration attribution

def assign_narration_speaker(conn, chapter_id: str, character_id: str | None, *,
                             source: str = "heuristic",
                             only_unattributed: bool = False,
                             preserve_manual: bool = False) -> int:
    """Bind a chapter's narration segments to one accepted character.

    ``None`` leaves the segments unattributed so the base voice is used. Only narration
    lines are touched; dialogue keeps its own attribution. ``only_unattributed`` keeps
    per-line LLM assignments intact when the rule-based fallback runs afterwards.
    ``preserve_manual`` protects operator-set narration rows from a chapter-level re-run.
    """
    query = update(narration_segments).where(
        narration_segments.c.chapter_id == chapter_id,
        narration_segments.c.kind == "narration")
    if only_unattributed:
        query = query.where(narration_segments.c.character_id.is_(None))
    if preserve_manual:
        query = query.where(sa.or_(
            narration_segments.c.attribution_source != "manual",
            narration_segments.c.attribution_source.is_(None)))
    result = conn.execute(query.values(
        character_id=character_id,
        speaker_kind="character" if character_id else "unattributed",
        attribution_state="certain" if character_id else "unattributed",
        attribution_source=source if character_id else "none"))
    return int(result.rowcount or 0)


def apply_attribution(conn, chapter_id: str,
                      assignments: Mapping[str, str | None], *,
                      source: str = "llm") -> int:
    """Apply ``segment_id -> character_id`` (``None`` = base voice) in one transaction."""
    if not assignments:
        return 0
    by_character: dict[str | None, list[str]] = {}
    for segment_id, character_id in assignments.items():
        by_character.setdefault(character_id, []).append(segment_id)
    changed = 0
    for character_id, segment_ids in by_character.items():
        result = conn.execute(
            update(narration_segments)
            .where(narration_segments.c.chapter_id == chapter_id,
                   narration_segments.c.id.in_(segment_ids))
            .values(character_id=character_id,
                    speaker_kind="character" if character_id else "unattributed",
                    attribution_state="certain" if character_id else "unattributed",
                    attribution_source=source if character_id else "none"))
        changed += int(result.rowcount or 0)
    return changed


def chapter_content_hash(conn, chapter_id: str) -> str:
    """Stable hash of the line sequence a chapter's attribution was computed from."""
    rows = conn.execute(
        select(narration_segments.c.ordinal, narration_segments.c.kind,
               narration_segments.c.text)
        .where(narration_segments.c.chapter_id == chapter_id)
        .order_by(narration_segments.c.ordinal)
    ).all()
    return sha256_hex("\n".join(f"{ordinal}|{kind}|{text}"
                                for ordinal, kind, text in rows))


def cast_hash(characters: Sequence[dict]) -> str:
    """Hash of the accepted cast names and aliases; voices are deliberately excluded."""
    parts = []
    for row in sorted(characters, key=lambda item: str(item.get("canonical_name", "")).casefold()):
        aliases = sorted(str(alias).casefold()
                         for alias in (row.get("aliases") or []) if alias)
        parts.append(f'{str(row.get("canonical_name", "")).casefold()}|{",".join(aliases)}')
    return sha256_hex("\n".join(parts))


def get_chapter_attribution(conn, chapter_id: str) -> dict | None:
    row = conn.execute(select(chapter_attributions).where(
        chapter_attributions.c.chapter_id == chapter_id)).mappings().first()
    return dict(row) if row else None


def save_chapter_attribution(conn, chapter_id: str, *, content_hash: str,
                             cast_hash: str, prompt_version: str, route_stamp: str,
                             status: str, provider_id: str | None = None,
                             model: str | None = None,
                             context_window: int | None = None,
                             segments_total: int = 0,
                             segments_attributed: int = 0, windows: int = 0,
                             error: str | None = None) -> None:
    """Replace the cache/diagnostics row for one chapter.

    A freshly saved legacy pass replaces the live dialogue attribution, so any v7 cache
    row for the chapter is marked unapplied. Its proposals stay available as diagnostics.
    """
    conn.execute(delete(chapter_attributions).where(
        chapter_attributions.c.chapter_id == chapter_id))
    conn.execute(insert(chapter_attributions).values(
        chapter_id=chapter_id, content_hash=content_hash, cast_hash=cast_hash,
        prompt_version=prompt_version, route_stamp=route_stamp, status=status,
        provider_id=provider_id, model=model, context_window=context_window,
        segments_total=segments_total, segments_attributed=segments_attributed,
        windows=windows, error=error, updated_at=utcnow()))
    conn.execute(update(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id == chapter_id).values(
            applied=False, updated_at=utcnow()))


def delete_chapter_attribution(conn, chapter_id: str) -> None:
    conn.execute(delete(chapter_attributions).where(
        chapter_attributions.c.chapter_id == chapter_id))


# ---------------------------------------------------------------- v7 dialogue attribution

def dialogue_v7_content_hash(conn, chapter_id: str) -> str:
    """Stable hash of dialogue reconstruction inputs for the chapter.

    Includes the ordered segment text and the grouping/baseline metadata v7 uses to
    rebuild quote groups, so a change in paragraph/unit grouping or deterministic
    fallback invalidates the v7 cache.
    """
    rows = conn.execute(
        select(narration_segments.c.ordinal, narration_segments.c.kind,
               narration_segments.c.text, narration_segments.c.source_unit_ordinal,
               narration_segments.c.paragraph_ordinal,
               narration_segments.c.fallback_character_id)
        .where(narration_segments.c.chapter_id == chapter_id)
        .order_by(narration_segments.c.ordinal)
    ).all()
    return sha256_hex("\n".join(
        f"{ordinal}|{kind}|{text}|{unit}|{paragraph}|{fallback}"
        for ordinal, kind, text, unit, paragraph, fallback in rows))


def dialogue_v7_cast_hash(characters: Sequence[dict]) -> str:
    """Hash of the complete production cast: names, aliases, gender and role."""
    parts = []
    for row in sorted(
            characters,
            key=lambda item: str(item.get("canonical_name") or item.get("name") or "").casefold()):
        name = str(row.get("canonical_name") or row.get("name") or "").strip()
        aliases = sorted({str(alias).strip() for alias in (row.get("aliases") or [])
                          if str(alias).strip()}, key=str.casefold)
        persona = row.get("persona")
        if not isinstance(persona, Mapping):
            persona = {}
        gender = str(persona.get("gender_presentation") or "unknown").strip().casefold()
        role = str(row.get("role") or persona.get("role") or "").strip().casefold()
        parts.append(json.dumps(
            {"name": name, "aliases": aliases, "gender": gender, "role": role},
            sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    return sha256_hex("\n".join(parts))


def dialogue_v7_context_hash(*, pov_character_id: str | None = None,
                             pov_name: str | None = None,
                             title: str | None = None,
                             label: str | None = None) -> str:
    """Hash of the authoritative chapter POV/context supplied to the v7 prompt."""
    return sha256_hex(json.dumps({
        "pov_character_id": pov_character_id,
        "pov_name": pov_name,
        "title": title,
        "label": label,
    }, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def dialogue_v7_config_hash(config: Mapping[str, Any] | None = None,
                            **overrides: Any) -> str:
    """Hash of the v7 prompt/engine configuration and options."""
    payload = dict(config or {})
    payload.update(overrides)
    return sha256_hex(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":"), default=str))


def get_dialogue_attribution_v7(conn, chapter_id: str) -> dict | None:
    row = conn.execute(select(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id == chapter_id)).mappings().first()
    return dict(row) if row else None


def save_dialogue_attribution_v7(conn, chapter_id: str, *, content_hash: str,
                                 cast_hash: str, context_hash: str, config_hash: str,
                                 prompt_version: str, route_stamp: str, status: str,
                                 applied: bool = False,
                                 provider_id: str | None = None,
                                 model: str | None = None,
                                 context_window: int | None = None,
                                 groups_total: int = 0,
                                 groups_answered: int = 0, batches: int = 0,
                                 error: str | None = None) -> None:
    """Replace the v7 cache/diagnostics row for one chapter."""
    conn.execute(delete(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id == chapter_id))
    conn.execute(insert(dialogue_attributions_v7).values(
        chapter_id=chapter_id, content_hash=content_hash, cast_hash=cast_hash,
        context_hash=context_hash, config_hash=config_hash,
        prompt_version=prompt_version, route_stamp=route_stamp, status=status,
        provider_id=provider_id, model=model, context_window=context_window,
        groups_total=int(groups_total or 0),
        groups_answered=int(groups_answered or 0),
        batches=int(batches or 0), error=error, applied=bool(applied),
        updated_at=utcnow()))


def set_dialogue_attribution_v7_applied(conn, chapter_id: str,
                                        applied: bool) -> None:
    conn.execute(update(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id == chapter_id).values(
            applied=bool(applied), updated_at=utcnow()))


def delete_dialogue_attribution_v7(conn, chapter_id: str) -> None:
    """Drop a stale v7 cache row before a fresh pass so failures cannot look cached."""
    conn.execute(delete(dialogue_attributions_v7).where(
        dialogue_attributions_v7.c.chapter_id == chapter_id))


def list_dialogue_attribution_proposals_v7(conn, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        select(dialogue_attribution_proposals_v7)
        .where(dialogue_attribution_proposals_v7.c.chapter_id == chapter_id)
        .order_by(dialogue_attribution_proposals_v7.c.quote_index)
    ).mappings().all()
    return [dict(row) for row in rows]


def replace_dialogue_attribution_proposals_v7(conn, chapter_id: str,
                                              proposals: Sequence[dict]) -> None:
    """Atomically replace the per-quote diagnostics for one chapter."""
    conn.execute(delete(dialogue_attribution_proposals_v7).where(
        dialogue_attribution_proposals_v7.c.chapter_id == chapter_id))
    now = utcnow()
    for index, item in enumerate(proposals):
        conn.execute(insert(dialogue_attribution_proposals_v7).values(
            id=new_id("dp"),
            chapter_id=chapter_id,
            quote_index=int(item.get("quote_index", index)),
            source_unit_ordinal=item.get("source_unit_ordinal"),
            paragraph_ordinal=item.get("paragraph_ordinal"),
            segment_ids=list(item.get("segment_ids") or []),
            text=str(item.get("text") or ""),
            proposed_name=item.get("proposed_name"),
            proposed_character_id=item.get("proposed_character_id"),
            fallback_character_id=item.get("fallback_character_id"),
            status=str(item.get("status") or "unresolved"),
            forced_reason=item.get("forced_reason"),
            cue=item.get("cue"),
            options=item.get("options"),
            raw_answer=item.get("raw_answer"),
            updated_at=now))


def reset_dialogue_attribution(conn, chapter_id: str) -> int:
    """Reset non-manual dialogue rows to their deterministic ingest baseline.

    Operator corrections (``attribution_source='manual'``) are never touched. Used before
    a fresh legacy or active-v7 pass so unresolved groups do not keep a stale LLM pick.
    """
    fallback = narration_segments.c.fallback_character_id
    result = conn.execute(
        update(narration_segments)
        .where(narration_segments.c.chapter_id == chapter_id,
               narration_segments.c.kind == "dialogue",
               sa.or_(narration_segments.c.attribution_source != "manual",
                      narration_segments.c.attribution_source.is_(None)))
        .values(
            character_id=fallback,
            speaker_kind=sa.case((fallback.is_(None), "unattributed"),
                                 else_="character"),
            attribution_state=sa.case((fallback.is_(None), "unattributed"),
                                      else_="uncertain"),
            attribution_source=sa.case((fallback.is_(None), "none"),
                                       else_="heuristic"),
        ))
    return int(result.rowcount or 0)


def get_chapter_narration_voice(conn, chapter_id: str) -> dict | None:
    row = conn.execute(select(chapter_narration_voices).where(
        chapter_narration_voices.c.chapter_id == chapter_id)).mappings().first()
    return dict(row) if row else None


def save_chapter_narration_voice(conn, chapter_id: str, *, content_hash: str,
                                 cast_hash: str, prompt_version: str,
                                 route_stamp: str, mode: str,
                                 character_id: str | None, confidence: float = 0.0,
                                 evidence: str | None = None, state: str = "unresolved",
                                 error: str | None = None) -> None:
    """Replace the narrative-voice decision for one chapter."""
    conn.execute(delete(chapter_narration_voices).where(
        chapter_narration_voices.c.chapter_id == chapter_id))
    conn.execute(insert(chapter_narration_voices).values(
        chapter_id=chapter_id, content_hash=content_hash, cast_hash=cast_hash,
        prompt_version=prompt_version, route_stamp=route_stamp, mode=mode,
        character_id=character_id, confidence=float(confidence or 0.0),
        evidence=evidence, state=state, error=error, updated_at=utcnow()))


def get_narration_override(conn, work_id: str, chapter_ordinal: int) -> dict | None:
    row = conn.execute(select(narration_overrides).where(
        narration_overrides.c.work_id == work_id,
        narration_overrides.c.chapter_ordinal == chapter_ordinal)).mappings().first()
    return dict(row) if row else None


def set_narration_override(conn, work_id: str, chapter_ordinal: int,
                           character_id: str) -> None:
    conn.execute(delete(narration_overrides).where(
        narration_overrides.c.work_id == work_id,
        narration_overrides.c.chapter_ordinal == chapter_ordinal))
    conn.execute(insert(narration_overrides).values(
        work_id=work_id, chapter_ordinal=chapter_ordinal,
        character_id=character_id, updated_at=utcnow()))


def clear_narration_override(conn, work_id: str, chapter_ordinal: int) -> None:
    conn.execute(delete(narration_overrides).where(
        narration_overrides.c.work_id == work_id,
        narration_overrides.c.chapter_ordinal == chapter_ordinal))


def get_user_narration_override(conn, user_id: str, work_id: str,
                                chapter_ordinal: int) -> dict | None:
    row = conn.execute(select(user_narration_overrides).where(
        user_narration_overrides.c.user_id == user_id,
        user_narration_overrides.c.work_id == work_id,
        user_narration_overrides.c.chapter_ordinal == chapter_ordinal,
    )).mappings().first()
    return dict(row) if row else None


def list_user_narration_overrides(conn, user_id: str, work_id: str) -> dict[int, dict]:
    rows = conn.execute(select(user_narration_overrides).where(
        user_narration_overrides.c.user_id == user_id,
        user_narration_overrides.c.work_id == work_id,
    )).mappings().all()
    return {int(row["chapter_ordinal"]): dict(row) for row in rows}


def set_user_narration_override(conn, user_id: str, work_id: str,
                                chapter_ordinal: int, character_id: str) -> None:
    conn.execute(delete(user_narration_overrides).where(
        user_narration_overrides.c.user_id == user_id,
        user_narration_overrides.c.work_id == work_id,
        user_narration_overrides.c.chapter_ordinal == chapter_ordinal))
    conn.execute(insert(user_narration_overrides).values(
        user_id=user_id, work_id=work_id, chapter_ordinal=chapter_ordinal,
        character_id=character_id, updated_at=utcnow()))


def clear_user_narration_override(conn, user_id: str, work_id: str,
                                  chapter_ordinal: int) -> None:
    conn.execute(delete(user_narration_overrides).where(
        user_narration_overrides.c.user_id == user_id,
        user_narration_overrides.c.work_id == work_id,
        user_narration_overrides.c.chapter_ordinal == chapter_ordinal))


def get_chapter_by_ordinal(conn, revision_id: str, ordinal: int) -> dict | None:
    row = conn.execute(select(chapters).where(
        chapters.c.revision_id == revision_id,
        chapters.c.ordinal == ordinal,
    )).mappings().first()
    return dict(row) if row else None


def list_chapter_narration_voices(conn, revision_id: str) -> list[dict]:
    """Narration decision for every chapter of a revision, with the resolved name."""
    query = (
        select(chapters.c.id, chapters.c.ordinal, chapters.c.title,
               chapter_narration_voices, characters.c.canonical_name)
        .select_from(chapters
                     .outerjoin(chapter_narration_voices,
                                chapter_narration_voices.c.chapter_id == chapters.c.id)
                     .outerjoin(characters,
                                characters.c.id == chapter_narration_voices.c.character_id))
        .where(chapters.c.revision_id == revision_id)
        .order_by(chapters.c.ordinal)
    )
    return [dict(row) for row in conn.execute(query).mappings().all()]


def list_chapter_summaries(conn, *, revision_id: str | None = None,
                           chapter_id: str | None = None) -> list[dict]:
    query = select(chapter_summaries)
    if revision_id:
        query = query.where(chapter_summaries.c.revision_id == revision_id)
    if chapter_id:
        query = query.where(chapter_summaries.c.chapter_id == chapter_id)
    rows = conn.execute(query).mappings().all()
    return [dict(r) for r in rows]


def record_chapter_summaries(conn, revision_id: str,
                             summaries: Sequence[dict]) -> list[dict]:
    """``summaries``: [{"chapter_id": ..., "text": ...}] — one row per chapter with text."""
    out = []
    for item in summaries:
        if not item.get("text"):
            continue
        sid = new_id("cs")
        conn.execute(insert(chapter_summaries).values(
            id=sid, revision_id=revision_id, chapter_id=item["chapter_id"],
            text=item["text"], created_at=utcnow()))
        out.append({"id": sid, "revision_id": revision_id,
                    "chapter_id": item["chapter_id"], "text": item["text"]})
    return out


def list_scenes(conn, *, revision_id: str | None = None,
                chapter_id: str | None = None) -> list[dict]:
    query = select(scenes)
    if revision_id:
        query = query.where(scenes.c.revision_id == revision_id)
    if chapter_id:
        query = query.where(scenes.c.chapter_id == chapter_id)
    rows = conn.execute(query).mappings().all()
    return [dict(r) for r in rows]


def record_scenes(conn, revision_id: str, chapter_id: str,
                  ranges: Sequence[tuple[int, int]]) -> list[dict]:
    out = []
    for start, end in ranges:
        sid = new_id("sc")
        conn.execute(insert(scenes).values(
            id=sid, revision_id=revision_id, chapter_id=chapter_id,
            start_block=start, end_block=end, summary=None, created_at=utcnow()))
        out.append({"id": sid, "revision_id": revision_id, "chapter_id": chapter_id,
                    "start_block": start, "end_block": end})
    return out


def record_dialogue_correction(conn, *, work_id: str, segment_text_hash: str,
                               speaker_name: str, reason: str | None = None) -> dict:
    """Append a human correction (re-speaking) to the dialogue overlay.

    Work-scoped so the overlay survives reprocessing: ingest applies it by dialogue
    text hash to every revision of the work.
    """
    row = {
        "id": new_id("dc"), "work_id": work_id,
        "segment_text_hash": segment_text_hash, "speaker_name": speaker_name,
        "reason": reason, "created_at": utcnow(),
    }
    conn.execute(insert(dialogue_corrections).values(**row))
    return row


def list_dialogue_corrections(conn, work_id: str | None = None) -> list[dict]:
    query = select(dialogue_corrections)
    if work_id:
        query = query.where(dialogue_corrections.c.work_id == work_id)
    rows = conn.execute(
        query.order_by(dialogue_corrections.c.created_at.desc())).mappings().all()
    return [dict(r) for r in rows]


def chapter_blocks(conn, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        select(blocks).where(blocks.c.chapter_id == chapter_id)
        .order_by(blocks.c.ordinal)
    ).mappings().all()
    return [dict(row) for row in rows]


def chapter_segments(conn, chapter_id: str) -> list[dict]:
    rows = conn.execute(
        select(narration_segments, performance_directives,
               characters.c.canonical_name)
        .join(performance_directives,
              performance_directives.c.segment_id == narration_segments.c.id)
        .join(characters, characters.c.id == narration_segments.c.character_id, isouter=True)
        .where(narration_segments.c.chapter_id == chapter_id)
        .order_by(narration_segments.c.ordinal)
    ).mappings().all()
    return [dict(r) for r in rows]


def chapter_lines(conn, chapter_id: str) -> list[dict]:
    """Just the ordered line kinds and texts, for cheap whole-book POV scans."""
    rows = conn.execute(
        select(narration_segments.c.kind, narration_segments.c.text)
        .where(narration_segments.c.chapter_id == chapter_id)
        .order_by(narration_segments.c.ordinal)
    ).mappings().all()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------- voices

def _gender_constraint(persona: dict) -> tuple[str, bool]:
    """``(gender, hard)`` for voice selection.

    Only the LLM's own answer may hard-block an opposite-gender voice. Text-derived
    guesses are intentionally not trusted here: on dual-POV prose, pronouns near one lead
    routinely refer to the other, so a heuristic would confidently pick the wrong voice.
    Rows written before ``gender_source`` existed fall back to ``verified_by == "llm"``.
    """
    gender = str(persona.get("gender_presentation") or "unknown").lower()
    if gender not in {"f", "m"}:
        return "unknown", False
    try:
        confidence = float(persona.get("gender_confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    source = str(persona.get("gender_source") or "").lower()
    if not source:
        source = "llm" if str(persona.get("verified_by") or "").lower() == "llm" else "unknown"
    return gender, source == "llm" and confidence >= 0.6


def _preset_score(persona: dict, trait: dict, character_id: str, preset: str) -> float | None:
    """Score one preset for one character; ``None`` means a hard gender mismatch."""
    score = 0.0
    gender, hard = _gender_constraint(persona)
    trait_gender = str(trait.get("gender") or "unknown").lower()
    if hard and trait_gender not in {"unknown", gender}:
        return None
    if trait_gender == gender and gender in {"f", "m"}:
        score += 4.0
    accent = str(persona.get("accent_hint") or "unknown").lower()
    if accent in {"us", "gb"} and str(trait.get("accent") or "").lower() == accent:
        score += 2.0
    age = str(persona.get("age_band") or "adult").lower()
    tags = {str(tag).lower() for tag in trait.get("tags") or []}
    if age == "older" and "steady" in tags:
        score += 1.0
    if age in {"child", "young"} and "bright" in tags:
        score += 1.0
    for note in persona.get("notes") or []:
        if str(note).lower() in tags:
            score += 0.5
    # Stable tie-break: same work, same persona, same provider always picks the same voice.
    digest = sha256_hex(f"{character_id}|{preset}")
    score += int(digest[:8], 16) / (2 ** 32)
    return score


def _voice_usage(used: set[str] | Mapping[str, int] | None) -> dict[str, int]:
    """Normalise an assignment set or a preset→count mapping."""
    if not used:
        return {}
    if isinstance(used, Mapping):
        return {str(preset): int(count) for preset, count in used.items() if count}
    return {str(preset): 1 for preset in used}


def _language_key(code: str | None) -> str:
    return (code or "").strip().lower().replace("_", "-").split("-")[0]


def _language_presets(presets: Sequence[str], traits: dict[str, dict] | None,
                      language: str | None) -> list[str]:
    """Restrict a bank to voices that speak ``language`` (unknowns stay eligible)."""
    want = _language_key(language)
    if not want or not traits:
        return list(presets)
    compatible = []
    for preset in presets:
        languages = (traits.get(preset) or {}).get("languages")
        if not languages or want in {_language_key(code) for code in languages}:
            compatible.append(preset)
    return compatible or list(presets)


def _base_voice_choice(characters: Sequence[dict], presets: Sequence[str],
                       voice_traits: dict[str, dict] | None) -> tuple[str, str, str]:
    """Pick the base voice from cast gender evidence instead of blindly from the bank.

    The base profile reads every line that was not attributed to a character, including
    unresolved first-person narration, so the narrator's gender is the best available
    evidence. An explicit narrator role wins, then protagonist/lead roles. With no
    unambiguous evidence the provider's first preset stays the documented default.
    """
    traits = voice_traits or {}

    def preset_gender(preset: str) -> str:
        return str((traits.get(preset) or {}).get("gender") or "unknown").lower()

    def row_gender(row: dict) -> str:
        gender = str(((row.get("persona") or {}).get("gender_presentation")
                      or "unknown")).lower()
        return gender if gender in {"f", "m"} else "unknown"

    lead = re.compile(
        r"\b(?:protagonist|narrator|main\s+character|lead|hero|heroine)\b", re.I)
    narrator_rows = [r for r in characters
                     if re.search(r"\bnarrator\b", str(r.get("role") or ""), re.I)]
    lead_rows = [r for r in characters if lead.search(str(r.get("role") or ""))]
    gender, reason = "unknown", "no-cast-gender-evidence"
    for rows, tag in ((narrator_rows, "narrator-role"), (lead_rows, "lead-role")):
        found = {row_gender(r) for r in rows} - {"unknown"}
        if len(found) == 1:
            gender, reason = next(iter(found)), tag
            break
    matching = [p for p in presets if gender in {"f", "m"} and preset_gender(p) == gender]
    if matching:
        return matching[0], gender, reason
    neutral = [p for p in presets if preset_gender(p) in {"neutral", "unknown", "na"}]
    if neutral:
        return neutral[0], gender, "provider-neutral"
    return (presets[0] if presets else "default"), gender, reason + "-bank-default"


def pick_voice_preset(persona: dict, presets: Sequence[str], character_id: str,
                      voice_traits: dict[str, dict] | None = None,
                      used: set[str] | Mapping[str, int] | None = None) -> tuple[str, bool]:
    """Return ``(preset_id, reused)`` for a persona.

    Distinct presets are preferred so a cast sounds varied. An LLM-verified gender is a
    hard constraint: an opposite-gender preset is only reachable when the bank has no voice
    of the right gender at all. Unknown gender stays unconstrained and deterministic. When
    every suitable preset is already taken, the least-used one wins so a small bank does
    not pile the whole cast onto a single voice.
    """
    traits = voice_traits or {}
    presets = _language_presets(presets, traits, persona.get("language"))
    usage = _voice_usage(used)
    scored: list[tuple[float, str]] = []
    soft: list[tuple[float, str]] = []
    for preset in presets:
        score = _preset_score(persona, traits.get(preset) or {}, character_id, preset)
        if score is None:
            soft.append((_preset_score({**persona, "gender_confidence": 0.0},
                                       traits.get(preset) or {}, character_id, preset) or 0.0,
                         preset))
            continue
        scored.append((score, preset))
    pool = sorted(scored or soft, reverse=True)
    if not pool:
        return (next(iter(presets)), False)
    best = pool[0]
    # Keep the cast distinct only when an unused voice is close in quality. A correct
    # gender (+4) or accent (+2) match outranks merely being unused.
    unused = [item for item in pool if usage.get(item[1], 0) == 0]
    if unused and unused[0][0] >= best[0] - 1.0:
        chosen = unused[0]
    elif usage:
        # Bank exhausted: among near-best voices, prefer the one used least often.
        near_best = [item for item in pool if item[0] >= best[0] - 1.0]
        chosen = min(near_best, key=lambda item: (usage.get(item[1], 0), -item[0]))
    else:
        chosen = best
    return chosen[1], usage.get(chosen[1], 0) > 0


def _voice_speed(persona: dict, character_id: str, reused: bool) -> float:
    """Stable speed, with a small offset when two characters share a preset."""
    try:
        speed = float(persona.get("speed") or 1.0)
    except (TypeError, ValueError):
        speed = 1.0
    if reused:
        jitter = int(sha256_hex(f"{character_id}|speed")[:8], 16) % 5 - 2
        speed += jitter * 0.03
    return round(max(0.6, min(1.6, speed)), 3)


def _series_voice(binding: dict | None, presets: Sequence[str], reserved: str | None,
                  model_family: str) -> tuple[str, float] | None:
    """The preset an earlier book in this series bound to the character, if still usable."""
    if not binding:
        return None
    preset = binding.get("preset_id")
    if (not preset or preset not in presets or preset == reserved
            or binding.get("model_family") != model_family):
        return None
    try:
        speed = float((binding.get("params") or {}).get("speed", 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    return preset, speed


def _bind_series_voice(conn, binding: dict | None, *, preset: str, speed: float,
                       persona: dict, model_family: str, presets: Sequence[str],
                       reserved: str | None, force: bool = False) -> None:
    """Record a character's voice on the series identity (first book wins per engine)."""
    if (not binding or not preset or preset == reserved or preset not in presets):
        return
    if (not force and binding.get("preset_id")
            and binding.get("model_family") == model_family):
        return
    conn.execute(
        update(series_characters).where(series_characters.c.id == binding["id"])
        .values(preset_id=preset, model_family=model_family,
                params={"speed": speed}, persona=persona)
    )


def ensure_voices(conn, work_id: str, model_family: str, presets: Sequence[str],
                  *, voice_traits: dict[str, dict] | None = None,
                  persona_voices: bool = True, force: bool = False,
                  language: str | None = None) -> dict:
    """One base profile plus one profile per character, deterministic and incremental.

    The base profile has no character id and is used only for text that was not attributed
    to a character. With provider voice metadata, character presets come from the verified
    persona (gender cue, accent, age, style). New characters never reshuffle the cast; an
    improved persona on an auto row refreshes only that character's voice.

    ``force`` is the operator's explicit "recast for this engine" action: the base voice
    follows the cast's gender evidence and every character is re-picked, including
    manual/locked rows and presets the engine does not know. Existing usage counts are
    ignored so the new bank is allocated from scratch. Without ``force`` an existing
    profile is only refreshed when its persona changes or its preset is foreign.
    """
    presets = _language_presets(presets, voice_traits, language)
    if not presets:
        presets = ["default"]
    existing_rows = conn.execute(
        select(voice_profiles).where(voice_profiles.c.work_id == work_id)).mappings().all()
    created: dict[str, dict] = {
        ("base" if p["character_id"] is None else p["character_id"]): dict(p)
        for p in existing_rows
    }
    # Preset → assignment count for characters only. The base preset is reserved
    # separately, so it must not look like a taken character voice. A recast starts
    # empty so the new engine's bank is not biased by the old engine's usage.
    used: dict[str, int] = {}
    if not force:
        for profile in existing_rows:
            preset = profile["preset_id"]
            if profile["character_id"] and preset:
                used[preset] = used.get(preset, 0) + 1

    chars = conn.execute(
        select(characters).where(
            characters.c.work_id == work_id,
            characters.c.status != "stale",
        ).order_by(characters.c.canonical_name)
    ).mappings().all()
    base_preset, base_gender, _base_reason = _base_voice_choice(
        chars, presets, voice_traits)
    base_persona = {
        "role": "base",
        "gender_presentation": base_gender,
        "gender_confidence": 1.0 if base_gender in {"f", "m"} else 0.0,
        "gender_source": "cast" if base_gender in {"f", "m"} else "unknown",
        "age_band": "adult", "accent_hint": "unknown", "notes": [],
        "verified_by": "system", "origin": "system",
    }
    if "base" not in created:
        vid = new_id("vp")
        conn.execute(insert(voice_profiles).values(
            id=vid, scope="system", character_id=None, work_id=work_id, revision=1,
            source_type="preset", preset_id=base_preset, model_family=model_family,
            params={"speed": 1.0}, persona=base_persona, locked=True,
        ))
        created["base"] = {"id": vid, "preset_id": base_preset, "revision": 1}
    else:
        profile = created["base"]
        wanted = base_preset
        persona_changed = (profile.get("persona") or {}) != base_persona
        recast = force and (profile.get("preset_id") != wanted
                            or profile.get("model_family") != model_family
                            or persona_changed)
        if recast:
            revision = int(profile.get("revision") or 1) + 1
            conn.execute(update(voice_profiles).where(voice_profiles.c.id == profile["id"])
                         .values(preset_id=wanted, params={"speed": 1.0},
                                 persona=base_persona, model_family=model_family,
                                 revision=revision))
            created["base"] = {**profile, "preset_id": wanted, "revision": revision,
                               "params": {"speed": 1.0}, "persona": base_persona,
                               "model_family": model_family}
        elif persona_changed and (profile.get("persona") or {}).get("role") == "base":
            conn.execute(update(voice_profiles).where(voice_profiles.c.id == profile["id"])
                         .values(persona=base_persona, model_family=model_family))
            created["base"] = {**profile, "persona": base_persona,
                               "model_family": model_family}

    # Reserve the base preset so no character ever speaks with the base voice. A
    # single-voice bank still degrades to reuse.
    reserved = created["base"].get("preset_id") or (presets[0] if presets else None)
    bank = [preset for preset in presets if preset != reserved] or presets
    effective_base_gender = str(
        ((voice_traits or {}).get(reserved) or {}).get("gender")
        or base_gender or "unknown").lower()

    def assign(persona: dict, character_id: str, index: int) -> tuple[str, float]:
        if persona_voices and voice_traits:
            gender, hard = _gender_constraint(persona)
            if not hard:
                # Unknown/soft gender must not get an arbitrary opposite-gender voice.
                # A soft hint stays inside its own gender; a truly unknown character
                # stays inside the base voice's gender, or shares the base voice itself.
                hint = str(persona.get("gender_presentation") or "unknown").lower()
                if hint not in {"f", "m"}:
                    hint = effective_base_gender
                pool = [p for p in bank
                        if hint in {"f", "m"}
                        and str((voice_traits.get(p) or {}).get("gender")
                                or "").lower() == hint]
                if pool:
                    unused = [p for p in pool if used.get(p, 0) == 0]
                    chosen = sorted(
                        unused or pool,
                        key=lambda p: sha256_hex(f"{character_id}|{p}"))[0]
                    used[chosen] = used.get(chosen, 0) + 1
                    return chosen, _voice_speed(persona, character_id, used[chosen] > 1)
                return reserved, _voice_speed(persona, character_id, True)
            preset, reused = pick_voice_preset(
                persona, bank, character_id, voice_traits, used)
            return preset, _voice_speed(persona, character_id, reused)
        return bank[index % len(bank)], 1.0

    # Series identities carry the voice across books. Load the ones this cast links to;
    # a usable binding is authoritative, even over the per-book distinctness preference.
    series_ids = {ch["series_character_id"] for ch in chars
                  if ch["series_character_id"]}
    bindings: dict[str, dict] = {}
    if series_ids:
        bindings = {
            row["id"]: dict(row) for row in conn.execute(
                select(series_characters)
                .where(series_characters.c.id.in_(series_ids))).mappings().all()
        }

    for index, ch in enumerate(chars):
        persona = _character_persona({
            "role": ch["role"],
            "persona": ch["persona"],
            "verified_by": (ch["persona"] or {}).get("verified_by", "heuristic"),
        })
        profile = created.get(ch["id"])
        binding = bindings.get(ch["series_character_id"])
        inherited = _series_voice(binding, bank, reserved, model_family)
        if inherited is not None:
            preset, speed = inherited
            used[preset] = used.get(preset, 0) + 1
            if profile is None:
                vid = new_id("vp")
                conn.execute(insert(voice_profiles).values(
                    id=vid, scope="system", character_id=ch["id"], work_id=work_id,
                    revision=1, source_type="preset", preset_id=preset,
                    model_family=model_family, params={"speed": speed},
                    persona=persona, locked=False,
                ))
                created[ch["id"]] = {"id": vid, "preset_id": preset, "revision": 1}
                continue
            old_speed = float((profile.get("params") or {}).get("speed", 1.0))
            revision = int(profile.get("revision") or 1)
            if (preset != profile.get("preset_id")
                    or abs(speed - old_speed) > 1e-6
                    or profile.get("model_family") != model_family):
                revision += 1
            conn.execute(update(voice_profiles).where(voice_profiles.c.id == profile["id"])
                         .values(preset_id=preset, params={"speed": speed},
                                 persona=persona, model_family=model_family,
                                 revision=revision))
            created[ch["id"]] = {**profile, "preset_id": preset, "revision": revision,
                                 "params": {"speed": speed}, "persona": persona,
                                 "model_family": model_family}
            continue
        if profile is not None:
            # A re-ingest can improve the LLM persona. Refresh only auto/cast profiles;
            # corrections and the locked base voice are never reassigned. A forced recast
            # is the operator's call and ignores both rules.
            origin = (ch["persona"] or {}).get("origin", "cast")
            refreshable = force or (origin == "cast" and not profile.get("locked"))
            preset_unknown = bool(voice_traits) and profile.get("preset_id") not in voice_traits
            shares_base = bool(reserved) and profile.get("preset_id") == reserved
            persona_changed = (profile.get("persona") or {}) != persona
            family_changed = profile.get("model_family") != model_family
            if not refreshable:
                _bind_series_voice(
                    conn, binding, preset=profile.get("preset_id") or "",
                    speed=float((profile.get("params") or {}).get("speed", 1.0)),
                    persona=profile.get("persona") or persona,
                    model_family=profile.get("model_family") or model_family,
                    presets=presets, reserved=reserved, force=force)
                continue
            if not force and not (
                    persona_voices and voice_traits
                    and (persona_changed or preset_unknown or shares_base or family_changed)):
                _bind_series_voice(
                    conn, binding, preset=profile.get("preset_id") or "",
                    speed=float((profile.get("params") or {}).get("speed", 1.0)),
                    persona=profile.get("persona") or persona,
                    model_family=profile.get("model_family") or model_family,
                    presets=presets, reserved=reserved, force=force)
                continue
            previous = profile.get("preset_id")
            if previous and not force:
                used[previous] = max(0, used.get(previous, 0) - 1)
            preset, speed = assign(persona, ch["id"], index)
            old_speed = float((profile.get("params") or {}).get("speed", 1.0))
            revision = int(profile.get("revision") or 1)
            if (preset != profile.get("preset_id")
                    or abs(speed - old_speed) > 1e-6
                    or family_changed):
                revision += 1
            conn.execute(update(voice_profiles).where(voice_profiles.c.id == profile["id"])
                         .values(preset_id=preset, params={"speed": speed},
                                 persona=persona, model_family=model_family,
                                 revision=revision))
            created[ch["id"]] = {**profile, "preset_id": preset, "revision": revision,
                                 "params": {"speed": speed}, "persona": persona,
                                 "model_family": model_family}
            used[preset] = used.get(preset, 0) + 1
            _bind_series_voice(conn, binding, preset=preset, speed=speed, persona=persona,
                               model_family=model_family, presets=presets,
                               reserved=reserved, force=force)
            continue
        preset, speed = assign(persona, ch["id"], index)
        vid = new_id("vp")
        conn.execute(insert(voice_profiles).values(
            id=vid, scope="system", character_id=ch["id"], work_id=work_id, revision=1,
            source_type="preset", preset_id=preset, model_family=model_family,
            params={"speed": speed}, persona=persona, locked=False,
        ))
        used[preset] = used.get(preset, 0) + 1
        created[ch["id"]] = {"id": vid, "preset_id": preset, "revision": 1}
        _bind_series_voice(conn, binding, preset=preset, speed=speed, persona=persona,
                           model_family=model_family, presets=presets,
                           reserved=reserved, force=force)
    return created


def list_voice_profiles(conn, work_id: str) -> list[dict]:
    rows = conn.execute(
        select(
            voice_profiles,
            characters.c.canonical_name,
            characters.c.role.label("character_role"),
            characters.c.persona.label("character_persona"),
            characters.c.confidence.label("character_confidence"),
        )
        .join(characters, characters.c.id == voice_profiles.c.character_id, isouter=True)
        .where(voice_profiles.c.work_id == work_id)
    ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- render sets / cache

def get_or_create_render_set(conn, *, chapter_id: str, revision_id: str,
                             policy_version: str, model_family: str) -> dict:
    existing = conn.execute(
        select(render_sets).where(
            render_sets.c.chapter_id == chapter_id,
            render_sets.c.policy_version == policy_version,
            render_sets.c.model_family == model_family,
        )
    ).mappings().first()
    if existing:
        return dict(existing)
    rsid = new_id("rs")
    conn.execute(insert(render_sets).values(
        id=rsid, chapter_id=chapter_id, revision_id=revision_id, scope="system",
        policy_version=policy_version, model_family=model_family, status="draft",
        is_active=False, created_at=utcnow(),
    ))
    conn.execute(update(render_sets)
                 .where(render_sets.c.chapter_id == chapter_id,
                        render_sets.c.id != rsid)
                 .values(is_active=False))
    conn.execute(update(render_sets).where(render_sets.c.id == rsid).values(is_active=True))
    return dict(conn.execute(
        select(render_sets).where(render_sets.c.id == rsid)).mappings().one())


def set_render_set_status(conn, render_set_id: str, status: str) -> None:
    conn.execute(update(render_sets).where(render_sets.c.id == render_set_id)
                 .values(status=status))


def get_render_set(conn, render_set_id: str) -> dict:
    row = conn.execute(select(render_sets)
                       .where(render_sets.c.id == render_set_id)).mappings().first()
    if not row:
        raise NotFound("render set not found")
    return dict(row)


def active_render_set(conn, chapter_id: str) -> dict | None:
    row = conn.execute(
        select(render_sets).where(render_sets.c.chapter_id == chapter_id,
                                  render_sets.c.is_active.is_(True))
        .order_by(render_sets.c.created_at.desc()).limit(1)
    ).mappings().first()
    return dict(row) if row else None


def set_work_status(conn, work_id: str, status: str) -> None:
    conn.execute(update(works).where(works.c.id == work_id).values(status=status))


def delete_work(conn, work_id: str) -> dict:
    """Permanently remove a work and everything derived from it.

    Deletes the rows in foreign-key order (renders, segments, chapters, revisions,
    jobs, cast, voices, per-user library/progress state) and returns the media
    paths the caller should delete from disk after the transaction commits. The
    admin audit trail is deliberately kept.
    """
    work = conn.execute(select(works).where(works.c.id == work_id)).mappings().first()
    if not work:
        raise NotFound("work not found")

    def ids(query) -> list[str]:
        return list(conn.execute(query).scalars().all())

    revision_ids = ids(select(revisions.c.id).where(revisions.c.work_id == work_id))
    # Source documents (the uploaded/imported file) belong to the book too.
    source_paths = [path for path in conn.execute(
        select(revisions.c.source_path).where(revisions.c.work_id == work_id)).scalars()
        if path]
    source_paths += [path for path in conn.execute(
        select(uploads.c.path).where(uploads.c.work_id == work_id)).scalars() if path]
    upload_ids = ids(select(uploads.c.id).where(uploads.c.work_id == work_id))
    # A catalogue import job targets "adapter:identifier", not the work it creates.
    # Remove this owner's import job (and the admin's) with the book, but leave another
    # account's import of the same public edition alone.
    catalogue_targets = [
        f"{source}:{external}"
        for source, external in conn.execute(
            select(editions.c.source, editions.c.external_id)
            .join(revisions, revisions.c.edition_id == editions.c.id)
            .where(revisions.c.work_id == work_id))
        if source and external
    ]
    chapter_ids = ids(select(chapters.c.id)
                      .where(chapters.c.revision_id.in_(revision_ids)))
    segment_ids = ids(select(narration_segments.c.id)
                      .where(narration_segments.c.revision_id.in_(revision_ids)))
    render_set_ids = ids(select(render_sets.c.id)
                         .where(render_sets.c.chapter_id.in_(chapter_ids)))
    target_condition = jobs.c.target_id.in_(
        chapter_ids + revision_ids + render_set_ids + upload_ids + [work_id])
    if catalogue_targets:
        owners = [work["owner_id"]] if work["owner_id"] else []
        target_condition = sa.or_(
            target_condition,
            sa.and_(jobs.c.target_id.in_(catalogue_targets),
                    sa.or_(jobs.c.requested_by.in_(owners),
                           jobs.c.requested_by.is_(None))))
    job_ids = ids(select(jobs.c.id).where(target_condition))
    render_keys = ids(select(audio_renders.c.render_key).where(
        sa.or_(audio_renders.c.render_set_id.in_(render_set_ids),
               audio_renders.c.segment_id.in_(segment_ids))))
    asset_ids = ids(select(audio_renders.c.asset_id).where(
        audio_renders.c.render_key.in_(render_keys)))

    def remove(table, condition) -> None:
        conn.execute(delete(table).where(condition))

    if job_ids:
        remove(job_events, job_events.c.job_id.in_(job_ids))
        remove(render_claims, render_claims.c.job_id.in_(job_ids))
    if render_keys:
        remove(render_claims, render_claims.c.render_key.in_(render_keys))
        remove(audio_renders, audio_renders.c.render_key.in_(render_keys))
    if render_set_ids:
        remove(render_sets, render_sets.c.id.in_(render_set_ids))
    if job_ids:
        remove(jobs, jobs.c.id.in_(job_ids))
    if segment_ids:
        remove(performance_directives, performance_directives.c.segment_id.in_(segment_ids))
        remove(narration_segments, narration_segments.c.id.in_(segment_ids))
    if chapter_ids:
        remove(chapter_attributions, chapter_attributions.c.chapter_id.in_(chapter_ids))
        remove(dialogue_attribution_proposals_v7,
               dialogue_attribution_proposals_v7.c.chapter_id.in_(chapter_ids))
        remove(dialogue_attributions_v7,
               dialogue_attributions_v7.c.chapter_id.in_(chapter_ids))
        remove(chapter_narration_voices, chapter_narration_voices.c.chapter_id.in_(chapter_ids))
        remove(chapter_summaries, chapter_summaries.c.chapter_id.in_(chapter_ids))
        remove(scenes, scenes.c.chapter_id.in_(chapter_ids))
        remove(blocks, blocks.c.chapter_id.in_(chapter_ids))
        remove(bookmarks, bookmarks.c.chapter_id.in_(chapter_ids))
        remove(playback_progress, playback_progress.c.chapter_id.in_(chapter_ids))
        remove(chapters, chapters.c.id.in_(chapter_ids))
    if revision_ids:
        remove(chapter_summaries, chapter_summaries.c.revision_id.in_(revision_ids))
        remove(scenes, scenes.c.revision_id.in_(revision_ids))
        remove(duplicate_candidates,
              sa.or_(duplicate_candidates.c.revision_id.in_(revision_ids),
                     duplicate_candidates.c.candidate_id.in_(revision_ids)))
        remove(revisions, revisions.c.id.in_(revision_ids))
    # Only assets nothing else points at: a segment file can be shared.
    asset_paths: list[str] = []
    if asset_ids:
        remaining = select(audio_renders.c.asset_id)
        rows = conn.execute(select(assets.c.path).where(
            assets.c.id.in_(asset_ids), assets.c.id.not_in(remaining))).scalars().all()
        asset_paths = list(rows)
        remove(assets, assets.c.id.in_(asset_ids) & assets.c.id.not_in(remaining))
    for table in (voice_profiles, narration_overrides, user_narration_overrides,
                  dialogue_corrections, characters, hidden_works, library_entries,
                  playback_progress, bookmarks, uploads):
        remove(table, table.c.work_id == work_id)
    remove(editions, editions.c.work_id == work_id)
    remove(works, works.c.id == work_id)
    return {"work_id": work_id, "title": work["title"],
            "file_paths": asset_paths + source_paths}


def set_work_language(conn, work_id: str, language: str) -> None:
    """Persist the language resolved from the document itself (EPUB dc:language)."""
    conn.execute(update(works).where(works.c.id == work_id).values(language=language))


def set_revision_language(conn, revision_id: str, language: str) -> None:
    conn.execute(update(revisions).where(revisions.c.id == revision_id)
                 .values(language=language))


def work_for_chapter(conn, chapter_id: str) -> dict:
    row = conn.execute(
        select(works).join(revisions, revisions.c.work_id == works.c.id)
        .join(chapters, chapters.c.revision_id == revisions.c.id)
        .where(chapters.c.id == chapter_id)
    ).mappings().first()
    if not row:
        raise NotFound("work not found for chapter")
    return dict(row)


def existing_render_keys(conn, keys: Sequence[str]) -> set[str]:
    if not keys:
        return set()
    rows = conn.execute(
        select(audio_renders.c.render_key).where(audio_renders.c.render_key.in_(keys))
    ).scalars().all()
    return set(rows)


def claim_render_keys(conn, keys: Sequence[str], job_id: str, minutes: int = 20) -> set[str]:
    """Return the subset of keys this job now owns. Stale claims are stolen.

    A savepoint is used so a losing INSERT does not abort the surrounding transaction on
    PostgreSQL (SQLite tolerates it, but the code should not depend on that).
    """
    if not keys:
        return set()
    now = utcnow()
    expiry = now + _minutes(minutes)
    claimed: set[str] = set()
    for key in keys:
        try:
            with conn.begin_nested():
                conn.execute(insert(render_claims).values(
                    render_key=key, job_id=job_id, expires_at=expiry))
            claimed.add(key)
            continue
        except sa.exc.IntegrityError:
            pass
        row = conn.execute(select(render_claims)
                           .where(render_claims.c.render_key == key)).mappings().first()
        if not row:
            continue
        if row["job_id"] == job_id:
            # An earlier attempt of THIS job claimed it (e.g. crashed mid-render).
            # Re-own it so a retry renders instead of silently finding nothing to do.
            conn.execute(update(render_claims)
                         .where(render_claims.c.render_key == key)
                         .values(expires_at=expiry))
            claimed.add(key)
        elif row["expires_at"] < now:
            # Stale claim from another job: steal it.
            conn.execute(update(render_claims)
                         .where(render_claims.c.render_key == key)
                         .values(job_id=job_id, expires_at=expiry))
            claimed.add(key)
    return claimed


def _minutes(n: int):
    from datetime import timedelta
    return timedelta(minutes=n)


def release_claims(conn, keys: Sequence[str]) -> None:
    if keys:
        conn.execute(sa.delete(render_claims).where(render_claims.c.render_key.in_(keys)))


def insert_asset(conn, *, kind: str, path: str, sha256: str, size: int,
                 mime: str, duration_ms: int | None) -> str:
    """Content-addressed by path: an identical render key reuses the existing asset row."""
    existing = conn.execute(
        select(assets.c.id).where(assets.c.path == path)).scalar_one_or_none()
    if existing:
        return existing
    aid = new_id("as")
    try:
        with conn.begin_nested():
            conn.execute(insert(assets).values(
                id=aid, kind=kind, path=path, sha256=sha256, bytes=size, mime=mime,
                duration_ms=duration_ms, created_at=utcnow()))
    except sa.exc.IntegrityError:
        return conn.execute(
            select(assets.c.id).where(assets.c.path == path)).scalar_one()
    return aid


def insert_render(conn, *, render_key: str, segment_id: str, asset_id: str,
                  voice_profile_id: str, voice_profile_rev: int, model_id: str,
                  model_version: str, render_set_id: str, duration_ms: int,
                  shareable: bool = True, qc_status: str = "passed") -> bool:
    """Returns True if this call created the row. Losing the race is not an error."""
    try:
        with conn.begin_nested():
            conn.execute(insert(audio_renders).values(
                render_key=render_key, segment_id=segment_id, asset_id=asset_id,
                voice_profile_id=voice_profile_id, voice_profile_rev=voice_profile_rev,
                model_id=model_id, model_version=model_version,
                render_set_id=render_set_id, duration_ms=duration_ms,
                qc_status=qc_status, generated_by="system", shareable=shareable,
                created_at=utcnow(),
            ))
        return True
    except sa.exc.IntegrityError:
        return False


def renders_for_keys(conn, keys: Sequence[str]) -> dict[str, dict]:
    """Renders are global: the key is the identity, not the render set that first paid for it.

    This is what makes one book's audio reusable by another book with the same line and
    voice, and it is why ``audio_renders`` is queried by key rather than by render set.
    """
    if not keys:
        return {}
    rows = conn.execute(
        select(audio_renders, assets)
        .join(assets, assets.c.id == audio_renders.c.asset_id)
        .where(audio_renders.c.render_key.in_(keys))
    ).mappings().all()
    return {row["render_key"]: dict(row) for row in rows}


def prune_renders(conn, render_set_id: str) -> list[str]:
    """Delete one render set's cached segment audio rows; returns asset paths.

    Only rows this render set produced are removed: a render key cached by another
    chapter stays usable there. The caller deletes the files, so the cache never
    claims audio that no longer exists on disk.
    """
    rows = conn.execute(
        select(audio_renders.c.render_key, audio_renders.c.asset_id, assets.c.path)
        .join(assets, assets.c.id == audio_renders.c.asset_id)
        .where(audio_renders.c.render_set_id == render_set_id)
    ).mappings().all()
    if not rows:
        return []
    conn.execute(delete(audio_renders).where(
        audio_renders.c.render_key.in_([row["render_key"] for row in rows])))
    conn.execute(delete(assets).where(
        assets.c.id.in_([row["asset_id"] for row in rows])))
    return [row["path"] for row in rows]


def set_render_outputs(conn, render_set_id: str, *, master_path: str | None,
                       manifest_path: str | None, status: str,
                       progress: int, total: int,
                       voice_hash: str | None = None) -> None:
    values = {
        "master_path": master_path, "manifest_path": manifest_path, "status": status,
        "progress": progress, "total": total,
    }
    if voice_hash is not None:
        values["voice_hash"] = voice_hash
    conn.execute(update(render_sets).where(render_sets.c.id == render_set_id)
                 .values(**values))


def voice_hash(assignments: Sequence[dict]) -> str:
    """Stable identity of the voices chosen for a chapter's segments.

    Each assignment is ``{"segment_id", "profile_id", "revision", "preset_id"}``. Both
    a different speaker and a changed voice profile produce a different hash.
    """
    payload = [
        {
            "segment_id": str(item.get("segment_id") or ""),
            "profile_id": str(item.get("profile_id") or ""),
            "revision": int(item.get("revision") or 0),
            "preset_id": str(item.get("preset_id") or ""),
        }
        for item in assignments
    ]
    return sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def current_voice_hash(conn, chapter_id: str) -> str | None:
    """Voice identity for the chapter as it stands now, or None when it has no segments."""
    rows = chapter_segments(conn, chapter_id)
    if not rows:
        return None
    chapter = get_chapter(conn, chapter_id)
    revision = get_revision(conn, chapter["revision_id"])
    profiles = list_voice_profiles(conn, revision["work_id"])
    by_character = {row["character_id"]: row for row in profiles if row["character_id"]}
    base = next((row for row in profiles if row["character_id"] is None), None)
    assignments = []
    for row in rows:
        profile = by_character.get(row["character_id"]) or base
        if profile is None:
            continue
        assignments.append({
            "segment_id": row["id"], "profile_id": profile["id"],
            "revision": profile["revision"], "preset_id": profile["preset_id"],
        })
    return voice_hash(assignments) if assignments else None


def begin_forced_render(conn, render_set_id: str) -> int | None:
    """Start a forced re-render unless a live job already owns the render set.

    Returns the new generation, or ``None`` when a queued/running job is still working.
    The single UPDATE is atomic on SQLite and PostgreSQL, so two simultaneous force
    requests cannot create two jobs.
    """
    live = sa.exists().where(
        (jobs.c.id == render_sets.c.job_id)
        & jobs.c.state.in_(("queued", "running")))
    result = conn.execute(
        update(render_sets)
        .where(render_sets.c.id == render_set_id, ~live)
        .values(render_generation=render_sets.c.render_generation + 1))
    if not result.rowcount:
        return None
    return int(conn.execute(
        select(render_sets.c.render_generation)
        .where(render_sets.c.id == render_set_id)).scalar_one())


def update_render_progress(conn, render_set_id: str, progress: int, total: int) -> None:
    conn.execute(update(render_sets).where(render_sets.c.id == render_set_id)
                 .values(progress=progress, total=total, status="rendering"))


def chapter_progress(conn, chapter_id: str, render_set_id: str) -> tuple[int, int]:
    row = conn.execute(select(render_sets.c.progress, render_sets.c.total)
                       .where(render_sets.c.id == render_set_id)).mappings().first()
    return (int(row["progress"]), int(row["total"])) if row else (0, 0)


# ---------------------------------------------------------------- jobs

def enqueue(conn, *, kind: str, target_type: str, target_id: str,
            priority: int = 100, idempotency_key: str, total: int = 0,
            requested_by: str | None = None,
            payload: dict | None = None,
            request_ip: str | None = None,
            request_user_agent: str | None = None) -> tuple[str, bool]:
    """Returns (job_id, created). A duplicate enqueue is a no-op unless the previous
    attempt failed, in which case the existing job is requeued rather than duplicated.

    ``requested_by`` records whose private LLM configuration (if any) the worker should
    use. It is filled in on a re-request so an old queued/failed job does not keep a
    stale or missing attribution. ``payload`` is opaque handler input (JSON).
    ``request_ip``/``request_user_agent`` default to the current HTTP request's
    context (set by the API middleware) for the audit trail.
    """
    context = current_request_context()
    request_ip = request_ip or context.get("ip")
    request_user_agent = request_user_agent or context.get("user_agent")
    existing = conn.execute(
        select(jobs.c.id, jobs.c.state, jobs.c.requested_by)
        .where(jobs.c.idempotency_key == idempotency_key)
    ).mappings().first()
    if existing:
        if existing["state"] in {"failed", "cancelled", "dead"}:
            values: dict[str, Any] = {
                "state": "queued", "attempts": 0, "error": None,
                "lease_owner": None, "lease_expires_at": None,
                "requested_by": requested_by, "updated_at": utcnow(),
                "request_ip": request_ip, "request_user_agent": request_user_agent,
            }
            if payload is not None:
                values["payload"] = payload
            conn.execute(update(jobs).where(jobs.c.id == existing["id"]).values(**values))
            conn.execute(insert(job_events).values(
                job_id=existing["id"], event="requeued",
                detail={"reason": "duplicate request after failure"}, created_at=utcnow()))
            return existing["id"], True
        if requested_by and not existing["requested_by"]:
            conn.execute(update(jobs).where(jobs.c.id == existing["id"]).values(
                requested_by=requested_by, updated_at=utcnow()))
        return existing["id"], False
    jid = new_id("job")
    try:
        with conn.begin_nested():
            conn.execute(insert(jobs).values(
                id=jid, kind=kind, target_type=target_type, target_id=target_id,
                priority=priority, state="queued", idempotency_key=idempotency_key,
                attempts=0, max_attempts=3, total=total, created_at=utcnow(),
                updated_at=utcnow(), requested_by=requested_by, payload=payload,
                request_ip=request_ip, request_user_agent=request_user_agent))
    except sa.exc.IntegrityError:
        jid = conn.execute(select(jobs.c.id).where(
            jobs.c.idempotency_key == idempotency_key)).scalar_one()
        return jid, False
    conn.execute(insert(job_events).values(
        job_id=jid, event="queued", detail={"kind": kind}, created_at=utcnow()))
    return jid, True


def claim_job(conn, worker_id: str, lease_minutes: int = 15) -> dict | None:
    now = utcnow()
    sel = (select(jobs.c.id).where(jobs.c.state == "queued")
           .order_by(jobs.c.priority, jobs.c.created_at).limit(1))
    if conn.engine.dialect.name == "postgresql":
        sel = sel.with_for_update(skip_locked=True)
    jid = conn.execute(sel).scalar_one_or_none()
    if not jid:
        return None
    res = conn.execute(update(jobs).where(jobs.c.id == jid, jobs.c.state == "queued")
                       .values(state="running", lease_owner=worker_id,
                               lease_expires_at=now + _minutes(lease_minutes),
                               attempts=jobs.c.attempts + 1, updated_at=now))
    if not res.rowcount:
        return None
    conn.execute(insert(job_events).values(
        job_id=jid, event="claimed", detail={"worker": worker_id}, created_at=now))
    return dict(conn.execute(select(jobs).where(jobs.c.id == jid)).mappings().one())


def update_progress(conn, job_id: str, done: int, total: int) -> None:
    conn.execute(update(jobs).where(jobs.c.id == job_id)
                 .values(progress=done, total=total, updated_at=utcnow()))


def finish_job(conn, job_id: str) -> None:
    conn.execute(update(jobs).where(jobs.c.id == job_id)
                 .values(state="succeeded", progress=jobs.c.total, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="succeeded", created_at=utcnow()))


def fail_job(conn, job_id: str, *, code: str, message: str, retryable: bool,
             detail: dict | None = None) -> str:
    row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    state = "queued" if retryable and row["attempts"] < row["max_attempts"] else "failed"
    event_detail = {
        **(detail or {}),
        "code": code, "message": message, "retryable": bool(retryable),
        "attempt": int(row["attempts"]), "max_attempts": int(row["max_attempts"]),
    }
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state=state, error={"code": code, "message": message},
        lease_owner=None, lease_expires_at=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event=state, detail=event_detail,
        created_at=utcnow()))
    return state


def get_job(conn, job_id: str) -> dict:
    row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
    if not row:
        raise NotFound("job not found")
    return dict(row)


def changed_jobs(conn, *, since, user_id: str | None = None,
                 limit: int = 200) -> list[dict]:
    """Jobs touched after ``since``, oldest first. ``user_id`` scopes to one account.

    This is the live-update feed: one row per job state/progress change is enough for
    a client to refresh its books, chapters and admin views.
    """
    query = (select(jobs).where(jobs.c.updated_at > since)
             .order_by(jobs.c.updated_at, jobs.c.id).limit(limit))
    if user_id:
        query = query.where(jobs.c.requested_by == user_id)
    return [dict(row) for row in conn.execute(query).mappings().all()]


# ---------------------------------------------------------------- duplicate candidates

def set_revision_minhash(conn, revision_id: str, sig: list[int]) -> None:
    conn.execute(update(revisions).where(revisions.c.id == revision_id).values(minhash_sig=sig))


def record_duplicate_candidates(conn, revision_id: str,
                                min_sim: float = 0.5) -> list[dict]:
    """Append duplicate-candidate rows for this revision vs. earlier ones (no auto-merge)."""
    sig = conn.execute(
        select(revisions.c.minhash_sig).where(revisions.c.id == revision_id)
    ).scalar_one_or_none()
    if not sig:
        return []
    rows = conn.execute(
        select(revisions.c.id, revisions.c.minhash_sig).where(
            revisions.c.minhash_sig.is_not(None))).all()
    out: list[dict] = []
    for cand_id, cand_sig in rows:
        if cand_id == revision_id or not cand_sig:
            continue
        sim = signature_similarity(sig, cand_sig)
        if sim < min_sim:
            continue
        existing = conn.execute(select(duplicate_candidates.c.id).where(
            duplicate_candidates.c.revision_id == revision_id,
            duplicate_candidates.c.candidate_id == cand_id)).scalar_one_or_none()
        if existing:
            continue
        dpcid = new_id("dpc")
        conn.execute(insert(duplicate_candidates).values(
            id=dpcid, revision_id=revision_id, candidate_id=cand_id,
            similarity=round(sim, 3), created_at=utcnow()))
        out.append({"id": dpcid, "revision_id": revision_id,
                    "candidate_id": cand_id, "similarity": round(sim, 3)})
    return out


def list_duplicate_candidates(conn, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        select(duplicate_candidates).order_by(duplicate_candidates.c.created_at.desc())
        .limit(limit)).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- catalogue connectors

def list_connectors(conn) -> list[dict]:
    rows = conn.execute(
        select(catalogue_connectors).order_by(catalogue_connectors.c.adapter_id)
    ).mappings().all()
    return [dict(r) for r in rows]


def get_connector(conn, adapter_id: str) -> dict | None:
    row = conn.execute(
        select(catalogue_connectors).where(catalogue_connectors.c.adapter_id == adapter_id)
    ).mappings().first()
    return dict(row) if row else None


def set_connector_enabled(conn, adapter_id: str, enabled: bool) -> None:
    existing = get_connector(conn, adapter_id)
    if existing:
        conn.execute(update(catalogue_connectors).where(
            catalogue_connectors.c.id == existing["id"]).values(
            enabled=bool(enabled), updated_at=utcnow()))
    else:
        conn.execute(insert(catalogue_connectors).values(
            id=new_id("cc"), adapter_id=adapter_id, enabled=bool(enabled),
            updated_at=utcnow()))


def set_connector_health(conn, adapter_id: str, status: str, error: str | None = None,
                         last_run_at=None) -> None:
    existing = get_connector(conn, adapter_id)
    now = utcnow()
    if existing:
        conn.execute(update(catalogue_connectors).where(
            catalogue_connectors.c.id == existing["id"]).values(
            health_status=status, error=error,
            last_run_at=last_run_at if last_run_at is not None else existing["last_run_at"],
            updated_at=now))
    else:
        conn.execute(insert(catalogue_connectors).values(
            id=new_id("cc"), adapter_id=adapter_id, enabled=True,
            health_status=status, error=error, last_run_at=last_run_at,
            updated_at=now))


def job_is_live(job: Mapping[str, Any] | None, *, now=None) -> bool:
    """Queued, or running with a lease that has not expired.

    A crashed worker's job keeps ``state='running'`` until its lease runs out and
    something requeues it. Treating it as live in the meantime would block every
    new render of that chapter, so callers use this instead of the raw state.
    """
    if not job or job.get("state") not in {"queued", "running"}:
        return False
    if job["state"] == "running" and job.get("lease_expires_at"):
        return job["lease_expires_at"] > (now or utcnow())
    return True


def requeue_stale(conn, lease_minutes: int = 15) -> int:
    """Requeue running jobs whose lease has actually expired.

    The lease is the deadline: comparing it to ``now - lease`` (as an earlier version did)
    added a second 15-minute margin, so a long ingest could be claimed twice.
    """
    now = utcnow()
    stale_ids = conn.execute(select(jobs.c.id).where(
        jobs.c.state == "running", jobs.c.lease_expires_at < now)).scalars().all()
    if not stale_ids:
        return 0
    conn.execute(update(jobs).where(jobs.c.id.in_(stale_ids)).values(
        state="queued", lease_owner=None, lease_expires_at=None, updated_at=now))
    for job_id in stale_ids:
        conn.execute(insert(job_events).values(
            job_id=job_id, event="requeued",
            detail={"reason": "lease expired after worker loss"},
            created_at=now))
    return len(stale_ids)


def renew_job(conn, job_id: str, worker_id: str, lease_minutes: int = 15) -> bool:
    """Extend the lease of a job this worker still owns."""
    now = utcnow()
    res = conn.execute(update(jobs).where(
        jobs.c.id == job_id, jobs.c.state == "running",
        jobs.c.lease_owner == worker_id).values(
        lease_expires_at=now + _minutes(lease_minutes), updated_at=now))
    return bool(res.rowcount)


def requeue_job(conn, job_id: str, *, reason: str,
                refund_attempt: bool = True) -> None:
    """Put a job back in the queue without counting the interruption as a failed attempt."""
    row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
    if not row:
        return
    # A worker shutdown must not resurrect a job an operator paused or cancelled.
    if row["state"] != "running":
        return
    attempts = max(0, int(row["attempts"]) - (1 if refund_attempt else 0))
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state="queued", attempts=attempts, lease_owner=None, lease_expires_at=None,
        error=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="requeued", detail={"reason": reason},
        created_at=utcnow()))


# ---------------------------------------------------------------- uploads

def create_upload(conn, *, filename: str, path: str, size: int) -> str:
    return insert_upload(conn, upload_id=new_id("up"), filename=filename, path=path, size=size)


def insert_upload(conn, *, upload_id: str, filename: str, path: str, size: int,
                  work_id: str | None = None) -> str:
    conn.execute(insert(uploads).values(
        id=upload_id, filename=filename, path=path, size=size, status="received",
        work_id=work_id, created_at=utcnow()))
    return upload_id


def set_upload_token(conn, upload_id: str, *, token_hash: str, expires_at) -> None:
    conn.execute(update(uploads).where(uploads.c.id == upload_id).values(
        token_hash=token_hash, expires_at=expires_at))


def update_chapter(conn, chapter_id: str, *, title: str | None = None,
                   confidence: float | None = None) -> dict:
    values: dict = {}
    if title is not None:
        values["title"] = title
    if confidence is not None:
        values["confidence"] = float(confidence)
    if values:
        conn.execute(update(chapters).where(chapters.c.id == chapter_id).values(**values))
    return get_chapter(conn, chapter_id)


def update_chapter_word_count(conn, chapter_id: str, word_count: int) -> None:
    conn.execute(update(chapters).where(chapters.c.id == chapter_id)
                 .values(word_count=int(word_count)))


def update_upload(conn, upload_id: str, **values) -> None:
    conn.execute(update(uploads).where(uploads.c.id == upload_id).values(**values))


def queue_depth(conn) -> dict:
    rows = conn.execute(
        select(jobs.c.state, func.count()).group_by(jobs.c.state)).all()
    return {state: int(n) for state, n in rows}


def job_events_counts(conn) -> dict[str, int]:
    rows = conn.execute(
        select(job_events.c.event, func.count()).group_by(job_events.c.event)).all()
    return {event: int(n) for event, n in rows}


def _media_bytes(settings) -> int:
    root = settings.media_dir
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def metric_samples(settings, engine) -> list[dict]:
    """Prometheus samples derived from the database and the media tree.

    Gauges for live state (jobs by state, works by status, users, media bytes) and a
    cumulative counter per job-event type. Consumed by the API ``/metrics`` endpoint
    and the worker metrics server through ``aab_metrics.apply_samples``.
    """
    samples: list[dict] = []

    def add(name: str, labels: dict, value: float, kind: str = "gauge") -> None:
        samples.append({"name": name, "labels": labels, "value": value, "kind": kind})

    with engine.connect() as conn:
        for state, n in jobs_by_state(conn).items():
            add("aab_jobs_by_state", {"state": state}, int(n))
        for event, n in job_events_counts(conn).items():
            add("aab_job_events_total", {"event": event}, int(n), kind="counter")
        for status, n in works_by_status(conn).items():
            add("aab_works_by_status", {"status": status}, int(n))
        add("aab_users_total", {}, count_users(conn))
    add("aab_media_bytes", {}, _media_bytes(settings))
    return samples


# ---------------------------------------------------------------- users / sessions

def count_users(conn) -> int:
    return int(conn.execute(select(func.count()).select_from(users)).scalar_one())


def create_user(conn, *, email: str, password_hash: str, role: str = "user",
                display_name: str | None = None) -> dict:
    uid = new_id("usr")
    try:
        with conn.begin_nested():
            conn.execute(insert(users).values(
                id=uid, email=email, password_hash=password_hash, role=role,
                display_name=display_name, created_at=utcnow()))
    except sa.exc.IntegrityError:
        raise Conflict("email already registered") from None
    return get_user(conn, uid)


def update_user_display_name(conn, user_id: str, display_name: str | None) -> dict:
    conn.execute(update(users).where(users.c.id == user_id)
                 .values(display_name=display_name))
    return get_user(conn, user_id)


def get_user(conn, user_id: str) -> dict:
    row = conn.execute(select(users).where(users.c.id == user_id)).mappings().first()
    if not row:
        raise NotFound("user not found")
    return dict(row)


def get_user_by_email(conn, email: str) -> dict | None:
    row = conn.execute(select(users).where(users.c.email == email)).mappings().first()
    return dict(row) if row else None


def create_session(conn, *, user_id: str, token_hash: str, expires_at) -> str:
    sid = new_id("ses")
    conn.execute(insert(sessions).values(
        id=sid, user_id=user_id, token_hash=token_hash,
        expires_at=expires_at, created_at=utcnow()))
    return sid


def get_session_by_hash(conn, token_hash: str) -> dict | None:
    row = conn.execute(
        select(sessions).where(sessions.c.token_hash == token_hash)).mappings().first()
    return dict(row) if row else None


def rotate_session(conn, session_id: str, *, token_hash: str, expires_at) -> None:
    """Refresh-token rotation: the old digest stops matching the moment this commits."""
    conn.execute(update(sessions).where(sessions.c.id == session_id).values(
        token_hash=token_hash, expires_at=expires_at))


def revoke_session(conn, session_id: str) -> None:
    conn.execute(update(sessions)
                 .where(sessions.c.id == session_id, sessions.c.revoked_at.is_(None))
                 .values(revoked_at=utcnow()))


def update_user_password(conn, user_id: str, *, password_hash: str) -> None:
    conn.execute(update(users).where(users.c.id == user_id)
                 .values(password_hash=password_hash))


def mark_user_onboarded(conn, user_id: str) -> dict:
    """Idempotently record that this account has seen the introductory guide."""
    get_user(conn, user_id)
    conn.execute(update(users).where(
        users.c.id == user_id, users.c.onboarded_at.is_(None)
    ).values(onboarded_at=utcnow()))
    return get_user(conn, user_id)


def revoke_user_sessions(conn, user_id: str) -> int:
    """Invalidate every refresh token for a user (password change / account takeover)."""
    result = conn.execute(update(sessions)
                          .where(sessions.c.user_id == user_id,
                                 sessions.c.revoked_at.is_(None))
                          .values(revoked_at=utcnow()))
    return int(result.rowcount or 0)


# ---------------------------------------------------------------- library

def add_library_entry(conn, *, user_id: str, work_id: str) -> dict:
    existing = conn.execute(
        select(library_entries).where(library_entries.c.user_id == user_id,
                                      library_entries.c.work_id == work_id)
    ).mappings().first()
    if existing:
        # Re-adding a book the user had removed from their view restores it everywhere.
        conn.execute(delete(hidden_works)
                     .where(hidden_works.c.user_id == user_id,
                            hidden_works.c.work_id == work_id))
        return dict(existing)
    lid = new_id("lib")
    try:
        with conn.begin_nested():
            conn.execute(insert(library_entries).values(
                id=lid, user_id=user_id, work_id=work_id, created_at=utcnow()))
    except sa.exc.IntegrityError:
        pass
    conn.execute(delete(hidden_works)
                 .where(hidden_works.c.user_id == user_id,
                        hidden_works.c.work_id == work_id))
    row = conn.execute(
        select(library_entries).where(library_entries.c.user_id == user_id,
                                      library_entries.c.work_id == work_id)
    ).mappings().one()
    return dict(row)


def find_owned_catalogue_work(conn, *, owner_id: str, adapter_id: str,
                              identifier: str) -> dict | None:
    """A work this account previously imported from the same catalogue item.

    Edition provenance is authoritative. Audit rows backfill imports made before that
    provenance was stored, so deleting and re-importing an old book restores the same
    copy (audio, cast, bookmarks and progress) instead of creating a duplicate.
    """
    row = conn.execute(
        select(works)
        .join(editions, editions.c.work_id == works.c.id)
        .where(works.c.owner_id == owner_id,
               editions.c.source == adapter_id,
               editions.c.external_id == identifier)
        .order_by(works.c.created_at)
        .limit(1)
    ).mappings().first()
    if row:
        return dict(row)

    rows = conn.execute(
        select(works, admin_audit.c.after)
        .select_from(admin_audit.join(works, works.c.id == admin_audit.c.target_id))
        .where(admin_audit.c.action == "book.catalogue_import",
               works.c.owner_id == owner_id)
        .order_by(admin_audit.c.created_at.desc())
    ).mappings().all()
    work_columns = set(works.c.keys())
    for row in rows:
        after = row["after"]
        if (isinstance(after, dict)
                and after.get("adapter") == adapter_id
                and after.get("identifier") == identifier):
            return {key: row[key] for key in work_columns}
    return None


def latest_job_for_work(conn, work_id: str) -> str | None:
    """The most recent job that produced content for a work (for UI polling)."""
    return conn.execute(
        select(jobs.c.id)
        .join(revisions, revisions.c.id == jobs.c.target_id)
        .where(revisions.c.work_id == work_id)
        .order_by(jobs.c.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def remove_library_entry(conn, *, user_id: str, work_id: str) -> bool:
    res = conn.execute(sa.delete(library_entries)
                       .where(library_entries.c.user_id == user_id,
                              library_entries.c.work_id == work_id))
    return bool(res.rowcount)


def hide_work(conn, *, user_id: str, work_id: str) -> dict:
    """Remove one work from a user's home and shelf without touching the work itself."""
    existing = conn.execute(
        select(hidden_works).where(hidden_works.c.user_id == user_id,
                                   hidden_works.c.work_id == work_id)
    ).mappings().first()
    if not existing:
        hid = new_id("hid")
        try:
            with conn.begin_nested():
                conn.execute(insert(hidden_works).values(
                    id=hid, user_id=user_id, work_id=work_id, created_at=utcnow()))
        except sa.exc.IntegrityError:
            pass
    # "Delete" leaves the shelf as well; the hidden row is what keeps it out of Home.
    conn.execute(delete(library_entries)
                 .where(library_entries.c.user_id == user_id,
                        library_entries.c.work_id == work_id))
    row = conn.execute(
        select(hidden_works).where(hidden_works.c.user_id == user_id,
                                   hidden_works.c.work_id == work_id)
    ).mappings().one()
    return dict(row)


def unhide_work(conn, *, user_id: str, work_id: str) -> bool:
    res = conn.execute(delete(hidden_works)
                       .where(hidden_works.c.user_id == user_id,
                              hidden_works.c.work_id == work_id))
    return bool(res.rowcount)


def is_work_hidden(conn, *, user_id: str, work_id: str) -> bool:
    row = conn.execute(
        select(hidden_works.c.id).where(hidden_works.c.user_id == user_id,
                                        hidden_works.c.work_id == work_id)
    ).first()
    return row is not None


def list_hidden_works(conn, user_id: str) -> list[dict]:
    """Works this user removed from their view, newest first."""
    chapter_count = (
        select(chapters.c.revision_id, func.count().label("n"))
        .group_by(chapters.c.revision_id).subquery()
    )
    rows = conn.execute(
        select(
            works,
            series.c.title.label("series_title"),
            hidden_works.c.created_at.label("hidden_at"),
            func.coalesce(func.max(chapter_count.c.n), 0).label("chapters"),
            func.coalesce(func.max(revisions.c.word_count), 0).label("word_count"),
        )
        .join(hidden_works, hidden_works.c.work_id == works.c.id)
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .join(revisions, revisions.c.work_id == works.c.id, isouter=True)
        .join(chapter_count, chapter_count.c.revision_id == revisions.c.id, isouter=True)
        .where(hidden_works.c.user_id == user_id)
        .group_by(works.c.id, series.c.title, hidden_works.c.created_at)
        .order_by(hidden_works.c.created_at.desc())
    ).mappings().all()
    return [dict(r) for r in rows]


def list_library(conn, user_id: str) -> list[dict]:
    """The user's shelf, shaped like a catalogue card.

    Covers, word counts and chapter counts are resolved here so the client does not have
    to fan out one progress/catalogue request per shelf item.
    """
    chapter_count = (
        select(chapters.c.revision_id, func.count().label("n"))
        .group_by(chapters.c.revision_id).subquery()
    )
    hidden = (select(hidden_works.c.work_id)
              .where(hidden_works.c.user_id == user_id))
    rows = conn.execute(
        select(
            works,
            series.c.title.label("series_title"),
            library_entries.c.created_at.label("added_at"),
            func.coalesce(func.max(chapter_count.c.n), 0).label("chapters"),
            func.coalesce(func.max(revisions.c.word_count), 0).label("word_count"),
        )
        .join(library_entries, library_entries.c.work_id == works.c.id)
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .join(revisions, revisions.c.work_id == works.c.id, isouter=True)
        .join(chapter_count, chapter_count.c.revision_id == revisions.c.id, isouter=True)
        .where(library_entries.c.user_id == user_id, ~works.c.id.in_(hidden))
        .group_by(works.c.id, series.c.title, library_entries.c.created_at)
        .order_by(library_entries.c.created_at.desc())
    ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- playback progress

def upsert_progress(conn, *, user_id: str, work_id: str, chapter_id: str,
                    position_ms: int, duration_ms: int | None) -> dict:
    row = conn.execute(
        select(playback_progress).where(playback_progress.c.user_id == user_id,
                                        playback_progress.c.chapter_id == chapter_id)
    ).mappings().first()
    if row:
        conn.execute(update(playback_progress)
                     .where(playback_progress.c.id == row["id"])
                     .values(position_ms=position_ms, duration_ms=duration_ms,
                             updated_at=utcnow()))
    else:
        pid = new_id("pg")
        try:
            with conn.begin_nested():
                conn.execute(insert(playback_progress).values(
                    id=pid, user_id=user_id, work_id=work_id, chapter_id=chapter_id,
                    position_ms=position_ms, duration_ms=duration_ms,
                    updated_at=utcnow()))
        except sa.exc.IntegrityError:
            conn.execute(update(playback_progress)
                         .where(playback_progress.c.user_id == user_id,
                                playback_progress.c.chapter_id == chapter_id)
                         .values(position_ms=position_ms, duration_ms=duration_ms,
                                 updated_at=utcnow()))
    return get_progress(conn, user_id=user_id, chapter_id=chapter_id)


def get_progress(conn, *, user_id: str, chapter_id: str) -> dict | None:
    row = conn.execute(
        select(playback_progress).where(playback_progress.c.user_id == user_id,
                                        playback_progress.c.chapter_id == chapter_id)
    ).mappings().first()
    return dict(row) if row else None


def reconcile_progress_duration(conn, *, chapter_id: str, duration_ms: int) -> int:
    """Re-fit saved positions to the chapter's current master duration.

    A re-render can shorten a chapter. A position from the older, longer master is
    then past the end: resuming it clamps to the end and the player treats it as
    finished, skipping to the next chapter. Reset those rows to the start and record
    the true duration for every row of the chapter. Returns rows touched.
    """
    if duration_ms <= 0:
        return 0
    result = conn.execute(
        update(playback_progress)
        .where(playback_progress.c.chapter_id == chapter_id)
        .values(
            duration_ms=duration_ms,
            position_ms=sa.case(
                (playback_progress.c.position_ms > duration_ms, 0),
                else_=playback_progress.c.position_ms,
            ),
        )
    )
    return int(result.rowcount or 0)


def list_work_progress(conn, *, user_id: str, work_id: str) -> list[dict]:
    """Progress rows for a book, most recently played first."""
    rows = conn.execute(
        select(playback_progress)
        .where(playback_progress.c.user_id == user_id,
               playback_progress.c.work_id == work_id)
        .order_by(playback_progress.c.updated_at.desc())
    ).mappings().all()
    return [dict(r) for r in rows]


def list_user_progress(conn, user_id: str) -> list[dict]:
    """Every progress row for an account (data export)."""
    rows = conn.execute(
        select(playback_progress)
        .where(playback_progress.c.user_id == user_id)
        .order_by(playback_progress.c.updated_at.desc())
    ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- bookmarks

def upsert_bookmark(conn, *, user_id: str, work_id: str, chapter_id: str,
                    position_ms: int, label: str | None = None) -> dict:
    """One bookmark per (user, chapter); re-saving replaces it."""
    now = utcnow()
    row = conn.execute(
        select(bookmarks).where(bookmarks.c.user_id == user_id,
                                bookmarks.c.chapter_id == chapter_id)
    ).mappings().first()
    if row:
        conn.execute(update(bookmarks)
                     .where(bookmarks.c.id == row["id"])
                     .values(position_ms=position_ms, label=label, updated_at=now))
    else:
        bid = new_id("bmk")
        try:
            with conn.begin_nested():
                conn.execute(insert(bookmarks).values(
                    id=bid, user_id=user_id, work_id=work_id, chapter_id=chapter_id,
                    position_ms=position_ms, label=label,
                    created_at=now, updated_at=now))
        except sa.exc.IntegrityError:
            conn.execute(update(bookmarks)
                         .where(bookmarks.c.user_id == user_id,
                                bookmarks.c.chapter_id == chapter_id)
                         .values(position_ms=position_ms, label=label,
                                 updated_at=now))
    return get_bookmark(conn, user_id=user_id, chapter_id=chapter_id)


def get_bookmark(conn, *, user_id: str, chapter_id: str) -> dict | None:
    row = conn.execute(
        select(bookmarks).where(bookmarks.c.user_id == user_id,
                                bookmarks.c.chapter_id == chapter_id)
    ).mappings().first()
    return dict(row) if row else None


def list_bookmarks(conn, user_id: str, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        select(bookmarks).where(bookmarks.c.user_id == user_id)
        .order_by(bookmarks.c.updated_at.desc()).limit(limit)
    ).mappings().all()
    return [dict(r) for r in rows]


def delete_bookmark(conn, bookmark_id: str) -> bool:
    res = conn.execute(delete(bookmarks).where(bookmarks.c.id == bookmark_id))
    return bool(res.rowcount)


# ---------------------------------------------------------------- admin: jobs

def list_jobs(conn, *, state: str | None = None, kind: str | None = None,
              limit: int = 50, offset: int = 0) -> dict:
    """Admin job queue with optional filters; newest first. ``total`` ignores paging."""
    query = select(jobs)
    if state:
        query = query.where(jobs.c.state == state)
    if kind:
        query = query.where(jobs.c.kind == kind)
    total = conn.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = conn.execute(
        query.order_by(jobs.c.created_at.desc()).limit(limit).offset(offset)
    ).mappings().all()
    return {"items": [dict(r) for r in rows], "total": int(total)}


def job_timeline(conn, job_id: str) -> list[dict]:
    rows = conn.execute(
        select(job_events).where(job_events.c.job_id == job_id)
        .order_by(job_events.c.created_at, job_events.c.id)
    ).mappings().all()
    return [dict(r) for r in rows]


def record_job_event(conn, job_id: str, event: str,
                     detail: dict | None = None) -> None:
    """Append one durable timeline row. Callers keep ``detail`` small and redacted."""
    conn.execute(insert(job_events).values(
        job_id=job_id, event=event, detail=detail, created_at=utcnow()))


def job_event_counts(conn, job_ids: Sequence[str]) -> dict[str, dict[str, int]]:
    """Event counts for a page of jobs, in one grouped query (no N+1)."""
    ids = list(dict.fromkeys(job_ids))
    if not ids:
        return {}
    rows = conn.execute(
        select(job_events.c.job_id, job_events.c.event, func.count())
        .where(job_events.c.job_id.in_(ids))
        .group_by(job_events.c.job_id, job_events.c.event)
    ).all()
    counts: dict[str, dict[str, int]] = {}
    for job_id, event, count in rows:
        counts.setdefault(job_id, {})[event] = int(count)
    return counts


def admin_retry_job(conn, job_id: str) -> dict:
    """Requeue a terminal job. Manual retries reset attempts; they do not consume max_attempts."""
    job = get_job(conn, job_id)
    if job["state"] not in {"failed", "cancelled", "dead"}:
        raise Conflict("only failed, cancelled or dead jobs can be retried")
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state="queued", attempts=0, error=None, progress=0,
        lease_owner=None, lease_expires_at=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="admin_retry",
        detail={"from": job["state"]}, created_at=utcnow()))
    return get_job(conn, job_id)


def admin_pause_job(conn, job_id: str) -> dict:
    """Pause a chapter TTS job. The worker stops between batches and keeps the cache."""
    job = get_job(conn, job_id)
    if job["kind"] != "tts.chapter":
        raise Conflict("only chapter TTS jobs can be paused")
    if job["state"] not in {"queued", "running"}:
        raise Conflict("only queued or running jobs can be paused")
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state="paused", lease_owner=None, lease_expires_at=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="admin_pause",
        detail={"from": job["state"]}, created_at=utcnow()))
    return get_job(conn, job_id)


def admin_resume_job(conn, job_id: str) -> dict:
    """Requeue a paused chapter TTS job without charging the interruption as an attempt."""
    job = get_job(conn, job_id)
    if job["kind"] != "tts.chapter":
        raise Conflict("only chapter TTS jobs can be resumed")
    if job["state"] != "paused":
        raise Conflict("only paused jobs can be resumed")
    attempts = max(0, int(job["attempts"]) - 1)
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state="queued", attempts=attempts, error=None,
        lease_owner=None, lease_expires_at=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="admin_resume",
        detail={"to": "queued"}, created_at=utcnow()))
    return get_job(conn, job_id)


def admin_cancel_job(conn, job_id: str) -> dict:
    """Cancel a non-running job. Running jobs are left alone — workers cannot be interrupted."""
    job = get_job(conn, job_id)
    if job["state"] not in {"queued", "failed", "dead", "paused"}:
        raise Conflict("only queued, failed, dead or paused jobs can be cancelled")
    conn.execute(update(jobs).where(jobs.c.id == job_id).values(
        state="cancelled", lease_owner=None, lease_expires_at=None, updated_at=utcnow()))
    conn.execute(insert(job_events).values(
        job_id=job_id, event="admin_cancel",
        detail={"from": job["state"]}, created_at=utcnow()))
    return get_job(conn, job_id)


def jobs_by_state(conn) -> dict[str, int]:
    rows = conn.execute(select(jobs.c.state, func.count()).group_by(jobs.c.state)).all()
    return {state: int(n) for state, n in rows}


# ---------------------------------------------------------------- admin: works / flags / audit

def list_all_works(conn) -> list[dict]:
    """Every work including private ones, with a chapter count — the admin catalogue."""
    chapter_count = (
        select(chapters.c.revision_id, func.count().label("n"))
        .group_by(chapters.c.revision_id).subquery()
    )
    voice_count = (
        select(voice_profiles.c.work_id,
               func.count().label("voice_count"),
               func.max(voice_profiles.c.model_family).label("voice_model_family"))
        .group_by(voice_profiles.c.work_id).subquery()
    )
    query = (
        select(works,
               users.c.email.label("owner_email"),
               series.c.title.label("series_title"),
               func.coalesce(func.max(chapter_count.c.n), 0).label("chapters"),
               func.coalesce(func.max(voice_count.c.voice_count), 0).label("voice_count"),
               func.max(voice_count.c.voice_model_family).label("voice_model_family"))
        .join(users, users.c.id == works.c.owner_id, isouter=True)
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .join(revisions, revisions.c.work_id == works.c.id, isouter=True)
        .join(chapter_count, chapter_count.c.revision_id == revisions.c.id, isouter=True)
        .join(voice_count, voice_count.c.work_id == works.c.id, isouter=True)
        .group_by(works.c.id, users.c.email, series.c.title)
        .order_by(works.c.created_at.desc())
    )
    return [dict(r) for r in conn.execute(query).mappings().all()]


def list_owned_works(conn, user_id: str) -> list[dict]:
    """A signed-in user's own books, including ones they removed from their view."""
    chapter_count = (
        select(chapters.c.revision_id, func.count().label("n"))
        .group_by(chapters.c.revision_id).subquery()
    )
    deleted = (
        select(hidden_works.c.work_id, hidden_works.c.created_at.label("deleted_at"))
        .where(hidden_works.c.user_id == user_id).subquery()
    )
    query = (
        select(works,
               series.c.title.label("series_title"),
               func.coalesce(func.max(chapter_count.c.n), 0).label("chapters"),
               deleted.c.deleted_at)
        .join(series, series.c.id == works.c.series_id, isouter=True)
        .join(revisions, revisions.c.work_id == works.c.id, isouter=True)
        .join(chapter_count, chapter_count.c.revision_id == revisions.c.id, isouter=True)
        .join(deleted, deleted.c.work_id == works.c.id, isouter=True)
        .where(works.c.owner_id == user_id)
        .group_by(works.c.id, series.c.title, deleted.c.deleted_at)
        .order_by(works.c.created_at.desc())
    )
    return [dict(r) for r in conn.execute(query).mappings().all()]


def admin_update_work(conn, work_id: str, *, shareable: bool | None = None,
                      status: str | None = None) -> dict:
    get_work(conn, work_id)  # raises NotFound before any write
    values = {}
    if shareable is not None:
        values["shareable"] = shareable
    if status is not None:
        values["status"] = status
    if values:
        conn.execute(update(works).where(works.c.id == work_id).values(**values))
    return get_work(conn, work_id)


def works_by_status(conn) -> dict[str, int]:
    rows = conn.execute(select(works.c.status, func.count()).group_by(works.c.status)).all()
    return {status: int(n) for status, n in rows}


def list_flags(conn) -> list[dict]:
    rows = conn.execute(
        select(feature_flags).order_by(feature_flags.c.key)
    ).mappings().all()
    return [dict(r) for r in rows]


KILL_SWITCH_KEY = "kill_switch"
KILL_SWITCH_MODES = ("normal", "cache_only", "hard_stop")


def get_kill_switch(conn) -> str:
    """The provider brake. Unknown/absent values mean ``normal``."""
    value = get_flag_value(conn, KILL_SWITCH_KEY)
    mode = value.get("mode") if isinstance(value, Mapping) else value
    return mode if mode in KILL_SWITCH_MODES else "normal"


def set_kill_switch(conn, mode: str) -> dict:
    if mode not in KILL_SWITCH_MODES:
        raise InvalidInput(
            f"unknown kill switch mode {mode!r}; expected one of "
            + ", ".join(KILL_SWITCH_MODES))
    return set_flag(conn, key=KILL_SWITCH_KEY, value=mode)


def get_flag_value(conn, key: str):
    return conn.execute(
        select(feature_flags.c.value).where(feature_flags.c.key == key)
    ).scalar_one_or_none()


def set_flag(conn, *, key: str, value) -> dict:
    now = utcnow()
    existing = conn.execute(
        select(feature_flags.c.updated_at)
        .where(feature_flags.c.key == key)
    ).mappings().first()
    if existing:
        conn.execute(update(feature_flags).where(feature_flags.c.key == key).values(
            value=value, updated_at=now))
    else:
        conn.execute(insert(feature_flags).values(key=key, value=value, updated_at=now))
    return {"key": key, "value": value, "updated_at": now}


def delete_flag(conn, key: str) -> bool:
    res = conn.execute(delete(feature_flags).where(feature_flags.c.key == key))
    return int(res.rowcount or 0) > 0


def record_audit(conn, *, actor: str, action: str, target_type: str,
                 target_id: str, before=None, after=None,
                 reason: str | None = None) -> str:
    """Append-only audit trail for every mutation; never updated or deleted by the app.

    Used by the admin plane (job/book/flag controls) and, at launch, by uploads and
    account actions. The future audit browsing UI reads this table.
    """
    audit_id = new_id("aud")
    conn.execute(insert(admin_audit).values(
        id=audit_id, actor=actor, action=action, target_type=target_type,
        target_id=target_id, before=before, after=after,
        reason=reason, created_at=utcnow()))
    return audit_id


def list_admin_actions(conn, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        select(admin_audit).order_by(admin_audit.c.created_at.desc())
        .limit(limit)
    ).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- admin: spend, budgets, audit browse


def record_spend(conn, *, scope: str, entity_id: str, quantity_ms: int,
                 cache_read: bool = False) -> dict:
    """One generation record: new audio is cache_read=False, cached plays are True."""
    sid = new_id("sp")
    conn.execute(insert(spend_records).values(
        id=sid, scope=scope, entity_id=entity_id, quantity_ms=int(quantity_ms),
        cache_read=bool(cache_read), created_at=utcnow()))
    return {"id": sid, "scope": scope, "entity_id": entity_id,
            "quantity_ms": int(quantity_ms), "cache_read": bool(cache_read)}


def spend_total_ms(conn, *, scope: str, entity_id: str) -> int:
    """Total newly generated milliseconds recorded for a scope+entity (cache excluded)."""
    return int(conn.execute(
        select(func.coalesce(func.sum(spend_records.c.quantity_ms), 0))
        .where(spend_records.c.scope == scope,
               spend_records.c.entity_id == entity_id,
               spend_records.c.cache_read.is_(False))
    ).scalar_one())


def get_budget(conn, *, scope: str, entity_id: str) -> dict | None:
    row = conn.execute(
        select(budgets).where(budgets.c.scope == scope, budgets.c.entity_id == entity_id)
    ).mappings().first()
    return dict(row) if row else None


def set_budget(conn, *, scope: str, entity_id: str, limit_ms: int) -> dict:
    now = utcnow()
    existing = conn.execute(
        select(budgets.c.id).where(budgets.c.scope == scope,
                                   budgets.c.entity_id == entity_id)
    ).mappings().first()
    if existing:
        conn.execute(update(budgets).where(budgets.c.id == existing["id"])
                     .values(limit_ms=int(limit_ms), updated_at=now))
    else:
        conn.execute(insert(budgets).values(
            id=new_id("bud"), scope=scope, entity_id=entity_id,
            limit_ms=int(limit_ms), created_at=now, updated_at=now))
    row = conn.execute(
        select(budgets).where(budgets.c.scope == scope, budgets.c.entity_id == entity_id)
    ).mappings().one()
    return dict(row)


def delete_budget(conn, *, scope: str, entity_id: str) -> bool:
    res = conn.execute(delete(budgets)
                       .where(budgets.c.scope == scope, budgets.c.entity_id == entity_id))
    return bool(res.rowcount)


def list_budgets(conn) -> list[dict]:
    rows = conn.execute(
        select(budgets).order_by(budgets.c.scope, budgets.c.entity_id)
    ).mappings().all()
    return [dict(r) for r in rows]


def exceeds_budget(conn, *, scope: str, entity_id: str) -> bool:
    """True when recorded new-generation spend is at/over the budget cap."""
    budget = get_budget(conn, scope=scope, entity_id=entity_id)
    if not budget:
        return False
    return spend_total_ms(conn, scope=scope, entity_id=entity_id) >= int(budget["limit_ms"])


def list_audit(conn, *, limit: int = 50, offset: int = 0, actor: str | None = None,
               action: str | None = None, target_type: str | None = None,
               target_id: str | None = None) -> tuple[list[dict], int]:
    """Paged, filterable audit events — newest first."""
    query = select(admin_audit)
    if actor is not None:
        query = query.where(admin_audit.c.actor == actor)
    if action is not None:
        query = query.where(admin_audit.c.action == action)
    if target_type is not None:
        query = query.where(admin_audit.c.target_type == target_type)
    if target_id is not None:
        query = query.where(admin_audit.c.target_id == target_id)
    total = int(conn.execute(
        select(func.count()).select_from(query.subquery())).scalar_one())
    rows = conn.execute(
        query.order_by(admin_audit.c.created_at.desc()).limit(limit).offset(offset)
    ).mappings().all()
    return [dict(r) for r in rows], total


# ---------------------------------------------------------------- LLM providers / routes

LLM_TASKS = ("vision", "chapters", "cast", "attribution")

_LLM_PROVIDER_COLUMNS = {c.name for c in llm_providers.columns}


def llm_providers_exist(conn) -> bool:
    return bool(conn.execute(select(func.count()).select_from(llm_providers)).scalar_one())


def seed_llm_config(conn, *, ollama_base_url: str, default_model: str) -> bool:
    """Create the built-in local provider and default routes once.

    Every task starts on the local provider, so an existing deployment behaves exactly as
    before until an admin adds another provider and routes a task to it.
    """
    if llm_providers_exist(conn):
        return False
    pid = new_id("lp")
    now = utcnow()
    conn.execute(insert(llm_providers).values(
        id=pid, name="local", kind="ollama", base_url=ollama_base_url,
        default_model=default_model, api_key_enc=None,
        capabilities={"vision": True, "json_mode": False},
        timeout_s=600.0, max_tokens=1200, enabled=True,
        created_at=now, updated_at=now,
    ))
    for task in LLM_TASKS:
        conn.execute(insert(llm_routes).values(
            task=task, provider_id=pid, model=None, fallback_provider_id=None,
            updated_at=now))
    return True


def list_llm_providers(conn) -> list[dict]:
    rows = conn.execute(select(llm_providers).order_by(llm_providers.c.name)).mappings()
    return [dict(r) for r in rows]


def get_llm_provider(conn, provider_id: str) -> dict:
    row = conn.execute(select(llm_providers).where(
        llm_providers.c.id == provider_id)).mappings().first()
    if not row:
        raise NotFound("llm provider not found")
    return dict(row)


def get_llm_provider_by_name(conn, name: str) -> dict | None:
    row = conn.execute(select(llm_providers).where(
        llm_providers.c.name == name)).mappings().first()
    return dict(row) if row else None


def create_llm_provider(conn, *, name: str, kind: str, base_url: str,
                        default_model: str, api_key_enc: str | None = None,
                        capabilities: dict | None = None, timeout_s: float = 90.0,
                        max_tokens: int = 1200, context_window: int | None = None,
                        enabled: bool = True) -> dict:
    pid = new_id("lp")
    now = utcnow()
    try:
        conn.execute(insert(llm_providers).values(
            id=pid, name=name, kind=kind, base_url=base_url,
            default_model=default_model, api_key_enc=api_key_enc or None,
            capabilities=capabilities or {}, timeout_s=timeout_s,
            max_tokens=max_tokens, context_window=context_window,
            enabled=enabled, created_at=now, updated_at=now,
        ))
    except sa.exc.IntegrityError as exc:
        raise Conflict(f"provider name {name!r} already exists") from exc
    return get_llm_provider(conn, pid)


def update_llm_provider(conn, provider_id: str, changes: dict) -> dict:
    get_llm_provider(conn, provider_id)
    payload = {k: v for k, v in changes.items()
               if k in _LLM_PROVIDER_COLUMNS and k not in {"id", "created_at"}}
    if payload:
        payload["updated_at"] = utcnow()
        conn.execute(update(llm_providers).where(
            llm_providers.c.id == provider_id).values(**payload))
    return get_llm_provider(conn, provider_id)


def delete_llm_provider(conn, provider_id: str) -> None:
    get_llm_provider(conn, provider_id)
    used = conn.execute(select(func.count()).select_from(llm_routes).where(
        (llm_routes.c.provider_id == provider_id)
        | (llm_routes.c.fallback_provider_id == provider_id))).scalar_one()
    if used:
        raise Conflict("provider is still routed to a task")
    conn.execute(delete(llm_providers).where(llm_providers.c.id == provider_id))


# ---------------------------------------------------------------- TTS providers / routes

TTS_TASKS = ("render",)
TTS_KINDS = ("kokoro", "supertonic3", "fake", "auto")
TTS_DEVICES = ("auto", "cpu", "gpu")

_TTS_PROVIDER_COLUMNS = {c.name for c in tts_providers.columns}


def tts_providers_exist(conn) -> bool:
    return bool(conn.execute(select(func.count()).select_from(tts_providers)).scalar_one())


def list_tts_providers(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        select(tts_providers).order_by(tts_providers.c.name)).mappings().all()]


def get_tts_provider(conn, provider_id: str) -> dict:
    row = conn.execute(select(tts_providers).where(
        tts_providers.c.id == provider_id)).mappings().first()
    if not row:
        raise NotFound("tts provider not found")
    return dict(row)


def create_tts_provider(conn, *, name: str, kind: str, model_dir: str | None = None,
                        device: str | None = None, total_steps: int = 8,
                        enabled: bool = True) -> dict:
    pid = new_id("tp")
    now = utcnow()
    conn.execute(insert(tts_providers).values(
        id=pid, name=name, kind=kind, model_dir=model_dir, device=device,
        total_steps=total_steps, enabled=enabled, created_at=now, updated_at=now))
    return get_tts_provider(conn, pid)


def update_tts_provider(conn, provider_id: str, changes: dict) -> dict:
    get_tts_provider(conn, provider_id)
    payload = {k: v for k, v in changes.items()
               if k in _TTS_PROVIDER_COLUMNS and k not in {"id", "created_at"}}
    if payload:
        payload["updated_at"] = utcnow()
        conn.execute(update(tts_providers).where(
            tts_providers.c.id == provider_id).values(**payload))
    return get_tts_provider(conn, provider_id)


def delete_tts_provider(conn, provider_id: str) -> None:
    get_tts_provider(conn, provider_id)
    used = conn.execute(select(func.count()).select_from(tts_routes).where(
        (tts_routes.c.provider_id == provider_id)
        | (tts_routes.c.fallback_provider_id == provider_id))).scalar_one()
    if used:
        raise Conflict("provider is still routed to a task")
    conn.execute(delete(tts_providers).where(tts_providers.c.id == provider_id))


def list_tts_routes(conn) -> dict[str, dict]:
    return {r["task"]: dict(r)
            for r in conn.execute(select(tts_routes)).mappings().all()}


def set_tts_route(conn, task: str, *, provider_id: str,
                  fallback_provider_id: str | None = None) -> dict:
    if task not in TTS_TASKS:
        raise InvalidInput(f"unknown TTS task {task!r}")
    get_tts_provider(conn, provider_id)
    if fallback_provider_id:
        get_tts_provider(conn, fallback_provider_id)
    conn.execute(delete(tts_routes).where(tts_routes.c.task == task))
    conn.execute(insert(tts_routes).values(
        task=task, provider_id=provider_id, fallback_provider_id=fallback_provider_id,
        updated_at=utcnow()))
    return list_tts_routes(conn)[task]


def seed_tts_config(conn, *, kind: str = "kokoro", device: str | None = None) -> bool:
    """Create one local provider + default route once; mirrors seed_llm_config."""
    if tts_providers_exist(conn):
        return False
    row = create_tts_provider(conn, name="local", kind=kind, device=device)
    for task in TTS_TASKS:
        conn.execute(insert(tts_routes).values(
            task=task, provider_id=row["id"], fallback_provider_id=None,
            updated_at=utcnow()))
    return True


def list_llm_routes(conn) -> dict[str, dict]:
    rows = conn.execute(select(llm_routes)).mappings()
    return {r["task"]: dict(r) for r in rows}


def set_llm_route(conn, task: str, *, provider_id: str, model: str | None = None,
                  fallback_provider_id: str | None = None) -> dict:
    if task not in LLM_TASKS:
        raise InvalidInput(f"unknown LLM task {task!r}")
    get_llm_provider(conn, provider_id)
    if fallback_provider_id:
        get_llm_provider(conn, fallback_provider_id)
    now = utcnow()
    conn.execute(delete(llm_routes).where(llm_routes.c.task == task))
    conn.execute(insert(llm_routes).values(
        task=task, provider_id=provider_id, model=(model or None),
        fallback_provider_id=fallback_provider_id or None, updated_at=now))
    return dict(conn.execute(select(llm_routes).where(
        llm_routes.c.task == task)).mappings().one())


def llm_config_stamp(conn) -> str:
    """Cheap cache key: changes whenever a provider or route row changes."""
    a = conn.execute(select(func.max(llm_providers.c.updated_at))).scalar()
    b = conn.execute(select(func.max(llm_routes.c.updated_at))).scalar()
    return f"{a or ''}|{b or ''}"


# ---------------------------------------------------------------- per-user LLM config

LLM_SHARED_ACCESS_KEY = "llm.shared_access"

_USER_LLM_COLUMNS = {c.name for c in user_llm_config.columns}


def llm_shared_access(conn) -> bool:
    """Whether users without a private provider may use the admin-managed setup.

    Defaults to True so an upgraded deployment behaves exactly as before until an
    administrator explicitly opts out.
    """
    value = get_flag_value(conn, LLM_SHARED_ACCESS_KEY)
    if value is None:
        return True
    if isinstance(value, Mapping):
        return bool(value.get("enabled", True))
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "off", "no"}
    return bool(value)


def get_user_llm_config(conn, user_id: str) -> dict | None:
    row = conn.execute(select(user_llm_config).where(
        user_llm_config.c.user_id == user_id)).mappings().first()
    return dict(row) if row else None


def upsert_user_llm_config(conn, user_id: str, **fields) -> dict:
    get_user(conn, user_id)  # 404 before any write
    payload = {key: value for key, value in fields.items()
               if key in _USER_LLM_COLUMNS and key != "user_id"}
    now = utcnow()
    existing = get_user_llm_config(conn, user_id)
    if existing:
        payload["updated_at"] = now
        conn.execute(update(user_llm_config).where(
            user_llm_config.c.user_id == user_id).values(**payload))
    else:
        payload.update(user_id=user_id, created_at=now, updated_at=now)
        conn.execute(insert(user_llm_config).values(**payload))
    return get_user_llm_config(conn, user_id) or {}


def delete_user_llm_config(conn, user_id: str) -> bool:
    result = conn.execute(delete(user_llm_config).where(
        user_llm_config.c.user_id == user_id))
    return bool(result.rowcount)


def user_llm_config_stamp(conn, user_id: str | None) -> str:
    if not user_id:
        return ""
    row = conn.execute(select(user_llm_config.c.updated_at).where(
        user_llm_config.c.user_id == user_id)).scalar_one_or_none()
    return str(row or "")


def list_user_llm_configs(conn) -> list[dict]:
    """Admin oversight: account identity plus provider metadata, never key material."""
    query = (select(users.c.id, users.c.email, users.c.role, user_llm_config)
             .join(user_llm_config, user_llm_config.c.user_id == users.c.id))
    return [dict(row) for row in conn.execute(query).mappings().all()]


# ---------------------------------------------------------------- shared-model quotas
#
# Accounts without a provider of their own may use the administrator's shared model.
# Their usage is derived from the jobs they requested, so a terminal failure gives the
# slot back automatically and nothing has to be kept in sync.

QUOTA_BOOKS_KEY = "quota.shared_books_per_week"
QUOTA_CHAPTERS_KEY = "quota.shared_chapters_per_day"
DEFAULT_BOOKS_PER_WEEK = 1
DEFAULT_CHAPTERS_PER_DAY = 2
BOOK_QUOTA_WINDOW = timedelta(days=7)
CHAPTER_QUOTA_WINDOW = timedelta(hours=24)
_FAILED_JOB_STATES = ("failed", "cancelled", "dead")


def _quota_limit(value, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def shared_model_limits(conn) -> dict:
    """Global shared-model allowance. Absent or invalid flags fall back to 1/2."""
    return {
        "books_per_week": _quota_limit(
            get_flag_value(conn, QUOTA_BOOKS_KEY), DEFAULT_BOOKS_PER_WEEK),
        "chapters_per_day": _quota_limit(
            get_flag_value(conn, QUOTA_CHAPTERS_KEY), DEFAULT_CHAPTERS_PER_DAY),
    }


def set_shared_model_limits(conn, *, books_per_week: int,
                            chapters_per_day: int) -> dict:
    set_flag(conn, key=QUOTA_BOOKS_KEY, value=int(books_per_week))
    set_flag(conn, key=QUOTA_CHAPTERS_KEY, value=int(chapters_per_day))
    return shared_model_limits(conn)


def list_users(conn) -> list[dict]:
    return [dict(row) for row in conn.execute(
        select(users).order_by(users.c.email)).mappings().all()]


def user_role(conn, user_id: str) -> str | None:
    return conn.execute(
        select(users.c.role).where(users.c.id == user_id)).scalar_one_or_none()


def lock_user(conn, user_id: str) -> None:
    """Serialise one account's quota check + enqueue.

    PostgreSQL takes a row lock; SQLite serialises writers anyway and ignores the
    clause, which is why tests can run on it unchanged.
    """
    conn.execute(select(users.c.id).where(users.c.id == user_id).with_for_update())


def pending_catalogue_imports(conn, user_id: str) -> int:
    """Imports still in flight; each reserves one book slot until its ingest job exists."""
    return int(conn.execute(
        select(func.count()).select_from(jobs).where(
            jobs.c.requested_by == user_id,
            jobs.c.kind == "catalogue.import",
            jobs.c.state.in_(("queued", "running")),
        )).scalar_one())


def _usage_summary(entities: dict, window: timedelta) -> dict:
    return {
        "used": len(entities),
        "entities": entities,
        "resets_at": min(entities.values()) + window if entities else None,
    }


def chapter_quota_usage(conn, user_id: str, *, now=None) -> dict:
    """Distinct chapters rendered by this account inside the rolling 24-hour window."""
    now = now or utcnow()
    rows = conn.execute(
        select(render_sets.c.chapter_id, func.max(jobs.c.created_at))
        .select_from(jobs.join(render_sets, jobs.c.target_id == render_sets.c.id))
        .where(jobs.c.requested_by == user_id,
               jobs.c.kind == "tts.chapter",
               jobs.c.created_at > now - CHAPTER_QUOTA_WINDOW,
               jobs.c.state.notin_(_FAILED_JOB_STATES))
        .group_by(render_sets.c.chapter_id)
    ).all()
    return _usage_summary({row[0]: row[1] for row in rows}, CHAPTER_QUOTA_WINDOW)


def book_quota_usage(conn, user_id: str, *, now=None) -> dict:
    """Distinct works this account prepared (ingested or rendered) in the rolling week."""
    now = now or utcnow()
    cutoff = now - BOOK_QUOTA_WINDOW
    entities: dict[str, Any] = {}
    ingest = conn.execute(
        select(revisions.c.work_id, func.max(jobs.c.created_at))
        .select_from(jobs.join(revisions, jobs.c.target_id == revisions.c.id))
        .where(jobs.c.requested_by == user_id,
               jobs.c.kind == "ingest.revision",
               jobs.c.created_at > cutoff,
               jobs.c.state.notin_(_FAILED_JOB_STATES))
        .group_by(revisions.c.work_id)
    ).all()
    renders = conn.execute(
        select(revisions.c.work_id, func.max(jobs.c.created_at))
        .select_from(jobs.join(render_sets, jobs.c.target_id == render_sets.c.id)
                     .join(chapters, render_sets.c.chapter_id == chapters.c.id)
                     .join(revisions, chapters.c.revision_id == revisions.c.id))
        .where(jobs.c.requested_by == user_id,
               jobs.c.kind == "tts.chapter",
               jobs.c.created_at > cutoff,
               jobs.c.state.notin_(_FAILED_JOB_STATES))
        .group_by(revisions.c.work_id)
    ).all()
    for work_id, last_at in (*ingest, *renders):
        entities[work_id] = max(entities.get(work_id, last_at), last_at)
    return _usage_summary(entities, BOOK_QUOTA_WINDOW)
