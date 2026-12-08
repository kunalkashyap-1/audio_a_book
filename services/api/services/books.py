"""Book use cases: upload, catalogue listing, detail.

SQL lives in ``aab_db``; this layer owns validation, file placement and transaction
boundaries. Routers never touch the engine directly.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import Engine

import aab_db as db
from aab_core import (AabError, Forbidden, InvalidInput, NotFound, Settings,
                      ensure_media_bytes, new_id, sha256_hex, utcnow)
from aab_ingest import detect_format, extract_metadata
from services.api.services import quota as quota_service

MAX_UPLOAD = 30 * 1024 * 1024
# The preview travels inline in JSON; a full-resolution cover is far larger than useful.
MAX_PREVIEW_COVER = 2 * 1024 * 1024

# Spec 03 (shared.works): the canonical rights_basis set. Public-domain sharing is
# a query-time predicate on ``rights_basis`` + territories; tightening the upload
# surface keeps garbage bases out of the DB.
RIGHTS_BASIS = frozenset({
    "public_domain_us", "public_domain_global", "licensed", "user_owned", "unknown",
})
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")
MAX_TITLE = 500    # works.title is String(500)
MAX_AUTHOR = 300   # works.author is String(300)
MAX_DESCRIPTION = 2000


def _clean_description(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if len(text) > MAX_DESCRIPTION:
        raise InvalidInput(f"Keep the description under {MAX_DESCRIPTION} characters.")
    return text


def title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[_\-]+", " ", stem).strip()
    return stem.title() or "Untitled"


def normalize_language(value: str | None) -> str:
    """Accept a BCP-47 tag (``en-US``, ``zh_Hans``) and store its base code.

    The narrators are banked per base language, so ``pt-BR`` and ``pt`` must cast the
    same voices. Unknown or malformed tags are rejected instead of silently becoming
    English; an empty value falls back to ``en`` for legacy clients.
    """
    raw = (value or "").strip().replace("_", "-").lower()
    if not raw:
        return "en"
    if not LANGUAGE_RE.fullmatch(raw):
        raise InvalidInput("Choose a language such as en, en-US or zh-Hans.")
    return raw.split("-", 1)[0]


def inspect_upload(*, filename: str, content: bytes,
                   language: str = "en") -> dict:
    """Read document metadata for the upload preview without storing anything."""
    if len(content) > MAX_UPLOAD:
        raise InvalidInput("That file is larger than 30 MB.")
    detect_format(filename, content)
    meta = extract_metadata(filename, content, normalize_language(language))
    cover = None
    if meta.cover:
        data, mime = meta.cover
        if len(data) <= MAX_PREVIEW_COVER:
            cover = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    return {"title": meta.title, "author": meta.author,
            "description": meta.description, "language": meta.language,
            "cover_data_url": cover}


def create_upload(settings: Settings, engine: Engine, *, filename: str, content: bytes,
                  title: str, author: str, language: str, rights_basis: str,
                  description: str | None = None,
                  owner_id: str | None = None,
                  series_title: str = "",
                  series_position: int | None = None,
                  admin: bool = False) -> dict:
    """Validate, store the source bytes, create the work/revision and enqueue ingest."""
    if len(content) > MAX_UPLOAD:
        raise InvalidInput("That file is larger than 30 MB.")
    ensure_media_bytes(settings, incoming=len(content))
    detect_format(filename, content)
    if rights_basis not in RIGHTS_BASIS:
        raise InvalidInput("Choose how you're allowed to share this book.")
    language = normalize_language(language)
    title = title.strip()
    if len(title) > MAX_TITLE:
        raise InvalidInput("That title is too long.")
    author = author.strip() or None
    if author is not None and len(author) > MAX_AUTHOR:
        raise InvalidInput("That author name is too long.")
    description = _clean_description(description)
    series_title, series_position = _clean_series(series_title, series_position)
    # Fail before writing bytes when the weekly allowance is clearly exhausted; the
    # transaction below re-checks under a lock for concurrent uploads.
    if owner_id:
        with engine.connect() as conn:
            quota_service.require_book_slot(conn, owner_id, admin=admin)

    upload_id = new_id("up")
    suffix = Path(filename).suffix.lower() or ".txt"
    stored = settings.media_dir / "uploads" / f"{upload_id}{suffix}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content)

    with engine.begin() as conn:
        if owner_id:
            db.lock_user(conn, owner_id)
            quota_service.require_book_slot(conn, owner_id, admin=admin)
        series_row = (db.get_or_create_series(conn, title=series_title, author=author)
                      if series_title else None)
        work = db.create_work(
            conn,
            title=title or title_from_filename(filename),
            author=author,
            language=language,
            rights_basis=rights_basis,
            description=description,
            owner_id=owner_id,
            series_id=series_row["id"] if series_row else None,
            series_position=series_position,
        )
        revision = db.create_revision(conn, work_id=work["id"],
                                      source_path=str(stored), language=language,
                                      rights_basis=rights_basis)
        db.insert_upload(conn, upload_id=upload_id, filename=filename,
                         path=str(stored), size=len(content), work_id=work["id"])
        db.record_audit(conn, actor=f"user:{owner_id}" if owner_id else "anonymous",
                        action="book.upload", target_type="upload",
                        target_id=upload_id)
        job_id, _created = db.enqueue(
            conn, kind="ingest.revision", target_type="revision",
            target_id=revision["id"], priority=50,
            idempotency_key=f"ingest:{revision['id']}",
            requested_by=owner_id,
        )
    return {"book_id": work["id"], "revision_id": revision["id"], "job_id": job_id}


def presign_upload(settings: Settings, engine: Engine, *, filename: str, title: str = "",
                   author: str = "", language: str = "en",
                   rights_basis: str = "public_domain_us",
                   description: str | None = None,
                   owner_id: str | None = None,
                   series_title: str = "",
                   series_position: int | None = None,
                   admin: bool = False) -> dict:
    """Create a work + revision and return a presigned PUT target for the file bytes.

    The client PUTs to ``upload_url?token=...``; the media router validates the signed
    token, stores the bytes and enqueues ingest. Requires a credential secret
    (``AAB_ADMIN_TOKEN`` or ``AAB_JWT_SECRET``).
    """
    secret = settings.admin_token or settings.jwt_secret
    if not secret:
        raise Forbidden("Uploads are not available on this server.")
    if rights_basis not in RIGHTS_BASIS:
        raise InvalidInput("Choose how you're allowed to share this book.")
    language = normalize_language(language)
    title = title.strip()
    if len(title) > MAX_TITLE:
        raise InvalidInput("That title is too long.")
    author = author.strip() or None
    if author is not None and len(author) > MAX_AUTHOR:
        raise InvalidInput("That author name is too long.")
    description = _clean_description(description)
    series_title, series_position = _clean_series(series_title, series_position)
    if owner_id:
        with engine.connect() as conn:
            quota_service.require_book_slot(conn, owner_id, admin=admin)

    upload_id = new_id("up")
    suffix = Path(filename).suffix.lower() or ".txt"
    stored = settings.media_dir / "uploads" / f"{upload_id}{suffix}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.touch()  # the client PUT will overwrite this with the real bytes

    with engine.begin() as conn:
        if owner_id:
            db.lock_user(conn, owner_id)
            quota_service.require_book_slot(conn, owner_id, admin=admin)
        series_row = (db.get_or_create_series(conn, title=series_title, author=author)
                      if series_title else None)
        work = db.create_work(conn, title=title or title_from_filename(filename),
                              author=author, language=language,
                              rights_basis=rights_basis, description=description,
                              owner_id=owner_id,
                              series_id=series_row["id"] if series_row else None,
                              series_position=series_position)
        revision = db.create_revision(conn, work_id=work["id"], source_path=str(stored),
                                      language=language, rights_basis=rights_basis)
        db.insert_upload(conn, upload_id=upload_id, filename=filename, path=str(stored),
                         size=0, work_id=work["id"])
        expires = utcnow() + timedelta(hours=1)
        token = hmac.new(secret.encode("utf-8"),
                         f"{upload_id}:{expires.isoformat()}".encode("utf-8"),
                         hashlib.sha256).hexdigest()
        db.set_upload_token(conn, upload_id, token_hash=sha256_hex(token),
                            expires_at=expires)
        db.record_audit(conn, actor=f"user:{owner_id}" if owner_id else "anonymous",
                        action="book.presign", target_type="upload", target_id=upload_id)
    return {
        "book_id": work["id"],
        "revision_id": revision["id"],
        "upload_id": upload_id,
        "upload_url": f"/media/uploads/{upload_id}",
        "upload_token": token,
        "expires_at": expires.isoformat(),
    }


def _clean_series(title: str, position: int | None) -> tuple[str, int | None]:
    title = (title or "").strip()
    if len(title) > 300:
        raise InvalidInput("That series title is too long.")
    if position is not None and (position < 0 or position > 10_000):
        raise InvalidInput("Choose a series position between 0 and 10000.")
    return title, position


def _summary(row: dict, *, mine: bool = False) -> dict:
    description = row.get("description")
    if description:
        # Catalogue cards show a short teaser; detail pages get the full text.
        description = description.strip()
        if len(description) > 500:
            description = description[:497].rsplit(" ", 1)[0] + "…"
    return {
        "id": row["id"], "title": row["title"], "author": row["author"],
        "language": row["language"], "status": row["status"],
        "chapters": int(row["chapters"]), "rights_basis": row["rights_basis"],
        "word_count": int(row.get("word_count") or 0),
        "description": description or None,
        "cover_url": row.get("cover_url"),
        "series_id": row.get("series_id"),
        "series_title": row.get("series_title"),
        "series_position": row.get("series_position"),
        "created_at": row["created_at"],
        # True only for the caller's own uploads/imports; never exposes owner ids.
        "mine": bool(mine),
    }


def request_m4b_export(engine: Engine, work_id: str) -> dict:
    """Queue the M4B export job; idempotent per work (roadmap Phase 5, P-4)."""
    with engine.begin() as conn:
        db.get_work(conn, work_id)  # 404 for unknown work
        job_id, created = db.enqueue(
            conn, kind="export.m4b", target_type="work", target_id=work_id,
            priority=15, idempotency_key=f"export.m4b:{work_id}")
    return {"job_id": job_id, "created": created, "status": "queued"}


def m4b_export_status(settings: Settings, engine: Engine, work_id: str) -> dict:
    """Where the exported M4B lives (when it exists)."""
    with engine.connect() as conn:
        db.get_work(conn, work_id)  # 404 for unknown work
    exported = (settings.media_dir / "exports" / f"{work_id}.m4b").is_file()
    return {
        "exported": exported,
        "master_url": f"/media/exports/{work_id}.m4b" if exported else None,
    }


def list_books(engine: Engine, *, shareable_only: bool, limit: int = 100,
               offset: int = 0, owner_id: str | None = None,
               hidden_for_user_id: str | None = None) -> dict:
    with engine.connect() as conn:
        rows = db.list_works(conn, shareable_only=shareable_only, owner_id=owner_id,
                             hidden_for_user_id=hidden_for_user_id)
    items = [_summary(row, mine=bool(owner_id and row.get("owner_id") == owner_id))
             for row in rows]
    return {"items": items[offset:offset + limit], "total": len(items),
            "limit": limit, "offset": offset}


def list_hidden_books(engine: Engine, user_id: str) -> list[dict]:
    """Works the user removed from their view; shaped like catalogue cards."""
    with engine.connect() as conn:
        rows = db.list_hidden_works(conn, user_id)
    return [_summary(row, mine=True) for row in rows]


def book_detail(engine: Engine, book_id: str, *, admin: bool = False,
                user_id: str | None = None,
                active_model: str | None = None) -> dict:
    """Full detail payload. Raises ``NotFound`` for an unknown id; the caller authorises."""
    with engine.connect() as conn:
        work = db.get_work(conn, book_id)
        # Ingest streams chapter rows in before the revision is ready, so read the
        # newest revision rather than only the active (ready) one. The chapter list
        # is then visible within seconds of upload; bodies fill in behind it.
        revision = db.latest_revision(conn, book_id)
        chapters = db.list_chapters_for_revision(conn, revision["id"]) if revision else []
        segment_counts = db.chapter_segment_counts(conn, revision["id"]) if revision else {}
        parsing = revision is not None and revision["status"] not in {"ready", "failed"}
        profile_rows = db.list_voice_profiles(conn, book_id)
        character_names = {row["id"]: row["canonical_name"]
                           for row in db.list_characters(conn, book_id)}
        user_overrides = (db.list_user_narration_overrides(conn, user_id, book_id)
                          if user_id else {})
        chapter_states = []
        for chapter in chapters:
            render_set = db.active_render_set(conn, chapter["id"])
            narration = db.get_chapter_narration_voice(conn, chapter["id"])
            global_override = db.get_narration_override(conn, book_id, chapter["ordinal"])
            user_override = user_overrides.get(chapter["ordinal"])
            override = user_override or global_override
            override_source = ("user" if user_override
                               else "global" if global_override else None)
            has_segments = segment_counts.get(chapter["id"], 0) > 0
            if render_set:
                status = render_set["status"]
            elif not has_segments:
                status = "processing" if parsing else "empty"
            else:
                status = "not_started"
            rendering = False
            if render_set and render_set["job_id"]:
                try:
                    rendering = db.get_job(conn, render_set["job_id"])["state"] in {
                        "queued", "running"}
                except AabError:
                    rendering = False
            audio_stale = bool(
                render_set and render_set.get("voice_hash")
                and render_set["voice_hash"] != db.current_voice_hash(conn, chapter["id"]))
            chapter_states.append({
                "id": chapter["id"],
                "ordinal": chapter["ordinal"],
                "title": chapter["title"],
                "word_count": chapter["word_count"],
                "pov_label": chapter.get("pov_label"),
                "status": status,
                "progress": render_set["progress"] if render_set else 0,
                "total": render_set["total"] if render_set else 0,
                "rendering": rendering,
                "audio_stale": audio_stale,
                "narration_mode": narration.get("mode") if narration else None,
                "narration_state": narration.get("state") if narration else None,
                "narration_character": character_names.get(narration.get("character_id"))
                if narration and narration.get("character_id") else None,
                "narration_confidence": narration.get("confidence") if narration else None,
                "narration_override_character_id": override["character_id"]
                if override else None,
                "narration_override_character": character_names.get(
                    override["character_id"]) if override else None,
                "narration_override_source": override_source,
            })
    voice_models = sorted({row["model_family"] for row in profile_rows
                           if row.get("model_family")})
    engine_mismatch = bool(active_model and voice_models
                           and active_model not in voice_models)
    cast = [
        {
            "character_id": row["character_id"],
            "name": row["canonical_name"] or "Base voice",
            "voice": row["preset_id"],
            "profile_id": row["id"],
            "role": row.get("character_role") or (
                "base" if row["character_id"] is None else "character"),
            "persona": row.get("character_persona") or row.get("persona") or {},
            "verified_by": (row.get("character_persona") or row.get("persona") or {})
            .get("verified_by"),
        }
        for row in profile_rows
    ]
    needs_attention = any(member["verified_by"] == "fallback" for member in cast)
    revision_error = revision["error"] if revision else None
    if revision_error and not admin:
        revision_error = ("We couldn't prepare this book. Try uploading it again, or use "
                          "a different file.")
    return {
        "work": dict(work),
        "chapters": chapter_states,
        "revision_status": revision["status"] if revision else None,
        "error": revision_error,
        "cast": cast,
        "needs_attention": needs_attention,
        "voice_model_family": voice_models[0] if voice_models else None,
        "active_model_family": active_model,
        "engine_mismatch": engine_mismatch,
        "owned_by_me": bool(user_id and work.get("owner_id") == user_id),
    }


def get_work(engine: Engine, book_id: str) -> dict:
    with engine.connect() as conn:
        return dict(db.get_work(conn, book_id))


def unknown_book(book_id: str) -> NotFound:
    return NotFound("book not found")
