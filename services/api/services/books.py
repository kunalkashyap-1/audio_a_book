"""Book use cases: upload, catalogue listing, detail.

SQL lives in ``aab_db``; this layer owns validation, file placement and transaction
boundaries. Routers never touch the engine directly.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import Engine

import aab_db as db
from aab_core import (AabError, Forbidden, InvalidInput, NotFound, Settings, new_id,
                      sha256_hex, utcnow)
from aab_ingest import detect_format

MAX_UPLOAD = 30 * 1024 * 1024

# Spec 03 (shared.works): the canonical rights_basis set. Public-domain sharing is
# a query-time predicate on ``rights_basis`` + territories; tightening the upload
# surface keeps garbage bases out of the DB.
RIGHTS_BASIS = frozenset({
    "public_domain_us", "public_domain_global", "licensed", "user_owned", "unknown",
})
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,3}$")
MAX_TITLE = 500    # works.title is String(500)
MAX_AUTHOR = 300   # works.author is String(300)


def title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[_\-]+", " ", stem).strip()
    return stem.title() or "Untitled"


def create_upload(settings: Settings, engine: Engine, *, filename: str, content: bytes,
                  title: str, author: str, language: str, rights_basis: str,
                  owner_id: str | None = None) -> dict:
    """Validate, store the source bytes, create the work/revision and enqueue ingest."""
    if len(content) > MAX_UPLOAD:
        raise InvalidInput("file larger than 30 MB")
    detect_format(filename, content)
    if rights_basis not in RIGHTS_BASIS:
        raise InvalidInput(f"unsupported rights_basis: {rights_basis!r}")
    if not LANGUAGE_RE.fullmatch(language or ""):
        raise InvalidInput("language must be a 2-3 letter code")
    title = title.strip()
    if len(title) > MAX_TITLE:
        raise InvalidInput("title is too long")
    author = author.strip() or None
    if author is not None and len(author) > MAX_AUTHOR:
        raise InvalidInput("author is too long")
    language = language or "en"

    upload_id = new_id("up")
    suffix = Path(filename).suffix.lower() or ".txt"
    stored = settings.media_dir / "uploads" / f"{upload_id}{suffix}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content)

    with engine.begin() as conn:
        work = db.create_work(
            conn,
            title=title or title_from_filename(filename),
            author=author,
            language=language,
            rights_basis=rights_basis,
            owner_id=owner_id,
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
        )
    return {"book_id": work["id"], "revision_id": revision["id"], "job_id": job_id}


def presign_upload(settings: Settings, engine: Engine, *, filename: str, title: str = "",
                   author: str = "", language: str = "en",
                   rights_basis: str = "public_domain_us",
                   owner_id: str | None = None) -> dict:
    """Create a work + revision and return a presigned PUT target for the file bytes.

    The client PUTs to ``upload_url?token=...``; the media router validates the signed
    token, stores the bytes and enqueues ingest. Requires a credential secret
    (``AAB_ADMIN_TOKEN`` or ``AAB_JWT_SECRET``).
    """
    secret = settings.admin_token or settings.jwt_secret
    if not secret:
        raise Forbidden(
            "AAB_ADMIN_TOKEN or AAB_JWT_SECRET must be set to use presigned uploads")
    if rights_basis not in RIGHTS_BASIS:
        raise InvalidInput(f"unsupported rights_basis: {rights_basis!r}")
    if not LANGUAGE_RE.fullmatch(language or ""):
        raise InvalidInput("language must be a 2-3 letter code")
    title = title.strip()
    if len(title) > MAX_TITLE:
        raise InvalidInput("title is too long")
    author = author.strip() or None
    if author is not None and len(author) > MAX_AUTHOR:
        raise InvalidInput("author is too long")
    language = language or "en"

    upload_id = new_id("up")
    suffix = Path(filename).suffix.lower() or ".txt"
    stored = settings.media_dir / "uploads" / f"{upload_id}{suffix}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.touch()  # the client PUT will overwrite this with the real bytes

    with engine.begin() as conn:
        work = db.create_work(conn, title=title or title_from_filename(filename),
                              author=author, language=language,
                              rights_basis=rights_basis, owner_id=owner_id)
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


def _summary(row: dict) -> dict:
    return {
        "id": row["id"], "title": row["title"], "author": row["author"],
        "language": row["language"], "status": row["status"],
        "chapters": int(row["chapters"]),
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
               offset: int = 0, owner_id: str | None = None) -> dict:
    with engine.connect() as conn:
        rows = db.list_works(conn, shareable_only=shareable_only, owner_id=owner_id)
    items = [_summary(row) for row in rows]
    return {"items": items[offset:offset + limit], "total": len(items),
            "limit": limit, "offset": offset}


def book_detail(engine: Engine, book_id: str) -> dict:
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
        chapter_states = []
        for chapter in chapters:
            render_set = db.active_render_set(conn, chapter["id"])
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
            })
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
    return {
        "work": dict(work),
        "chapters": chapter_states,
        "revision_status": revision["status"] if revision else None,
        "error": revision["error"] if revision else None,
        "cast": cast,
        "needs_attention": needs_attention,
    }


def get_work(engine: Engine, book_id: str) -> dict:
    with engine.connect() as conn:
        return dict(db.get_work(conn, book_id))


def unknown_book(book_id: str) -> NotFound:
    return NotFound("book not found")
