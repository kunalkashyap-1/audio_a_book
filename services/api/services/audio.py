"""Render use cases: request a chapter render, read render status, generate a whole book.

Idempotency lives here: requesting audio for an already-rendered or in-flight chapter
creates nothing, and a failed job is requeued rather than duplicated.
"""

from __future__ import annotations

import json

from sqlalchemy import Engine, text

import aab_db as db
from aab_core import AabError, Conflict, NotFound, Settings, utcnow
from aab_providers import TTSProvider
from aab_tts import POLICY_VERSION
from services.api.services import quota as quota_service

# What a player needs to start and resume a chapter. The full manifest also carries
# per-segment text, speaker and render keys, which can be megabytes for a long chapter.
LITE_MANIFEST_KEYS = (
    "chapter_id", "chapter_title", "chapter_ordinal", "work_id", "render_set_id",
    "render_generation", "duration_ms", "complete", "segment_count", "rendered_count",
    "master_url",
)


def chapter_work(engine: Engine, chapter_id: str) -> dict:
    """The work a chapter belongs to. Raises ``NotFound`` for an unknown chapter."""
    with engine.connect() as conn:
        db.get_chapter(conn, chapter_id)          # 404 for an unknown id
        return dict(db.work_for_chapter(conn, chapter_id))


def request_render(engine: Engine, provider: TTSProvider, chapter_id: str, *,
                   force: bool = False, rebuild: bool = False,
                   reason: str | None = None,
                   actor: str = "system", requested_by: str | None = None,
                   admin: bool = False) -> dict:
    """Queue a chapter render, optionally only when its voices actually changed.

    ``force`` is a voice-staleness check, not a blind rebuild: when the render set's
    stored voice hash already matches the chapter's current assignments, the ready audio
    is returned and no job is created. A changed speaker, a re-picked voice or a new
    profile revision starts a new generation.

    ``rebuild`` skips those checks and always starts a new generation for ready audio
    (unless a job is already live), which is how an operator replaces a bad master that
    was produced from the same text and voices.
    """
    with engine.connect() as conn:
        chapter = db.get_chapter(conn, chapter_id)
        work = db.work_for_chapter(conn, chapter_id)
        # Chapters stream in before their body is parsed. Rendering one without
        # narration segments would fail in the worker; answer clearly instead.
        if db.chapter_segment_count(conn, chapter_id) == 0:
            revision = db.get_revision(conn, chapter["revision_id"])
            if revision["status"] not in {"ready", "failed"}:
                raise Conflict("chapter is still being processed")
            raise Conflict("chapter has no narration segments")
        render_set = db.active_render_set(conn, chapter_id)
        live_job = None
        if render_set and render_set["job_id"]:
            try:
                live_job = db.get_job(conn, render_set["job_id"])
            except AabError:
                live_job = None
        current_hash = db.current_voice_hash(conn, chapter_id)

    if render_set:
        ready = render_set["status"] in {"ready", "ready_with_gaps"}
        if ready and not force and not rebuild:
            return {
                "job_id": render_set["job_id"], "status": render_set["status"],
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if force and not rebuild and ready and render_set.get("voice_hash") == current_hash:
            return {
                "job_id": render_set["job_id"], "status": render_set["status"],
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if db.job_is_live(live_job):
            return {
                "job_id": live_job["id"], "status": "rendering",
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if (force or rebuild) and ready:
            # Voices changed: start a new generation. The old master and manifest
            # stay in place until the worker atomically publishes the replacement.
            with engine.begin() as conn:
                generation = db.begin_forced_render(conn, render_set["id"])
                if generation is None:
                    live = (db.get_job(conn, render_set["job_id"])
                            if render_set["job_id"] else None)
                    return {
                        "job_id": live["id"] if live else render_set["job_id"],
                        "status": "rendering" if live else "queued",
                        "progress": render_set["progress"], "total": render_set["total"],
                        "render_generation": render_set.get("render_generation", 1),
                        "forced": False,
                    }
                if requested_by:
                    db.lock_user(conn, requested_by)
                    quota_service.require_book_slot(
                        conn, requested_by, work["id"], admin=admin)
                    quota_service.require_chapter_slot(
                        conn, requested_by, chapter_id, admin=admin)
                job_id, _created = db.enqueue(
                    conn, kind="tts.chapter", target_type="render_set",
                    target_id=render_set["id"], priority=10,
                    idempotency_key=f"tts:{render_set['id']}:{generation}", total=0,
                    requested_by=requested_by,
                )
                conn.execute(text("UPDATE render_sets SET job_id = :j WHERE id = :r"),
                             {"j": job_id, "r": render_set["id"]})
                db.record_audit(
                    conn, actor=actor, action="chapter.rerender",
                    target_type="chapter", target_id=chapter_id,
                    before={"render_generation": render_set.get("render_generation", 1),
                            "voice_hash": render_set.get("voice_hash")},
                    after={"render_generation": generation,
                           "voice_hash": current_hash},
                    reason=reason or ("manual rebuild" if rebuild
                                      else "voice assignment changed"))
            return {
                "job_id": job_id, "status": "queued", "progress": 0,
                "total": render_set["total"], "render_generation": generation,
                "forced": True,
            }
        # A failed or dead job falls through and is requeued by enqueue().

    with engine.begin() as conn:
        render_set = db.get_or_create_render_set(
            conn, chapter_id=chapter_id, revision_id=chapter["revision_id"],
            policy_version=POLICY_VERSION, model_family=provider.model_id,
        )
        if requested_by:
            db.lock_user(conn, requested_by)
            quota_service.require_book_slot(
                conn, requested_by, work["id"], admin=admin)
            quota_service.require_chapter_slot(
                conn, requested_by, chapter_id, admin=admin)
        job_id, _created = db.enqueue(
            conn, kind="tts.chapter", target_type="render_set",
            target_id=render_set["id"], priority=10,
            idempotency_key=f"tts:{render_set['id']}:"
                            f"{render_set.get('render_generation', 1)}", total=0,
            requested_by=requested_by,
        )
        conn.execute(text("UPDATE render_sets SET job_id = :j WHERE id = :r"),
                     {"j": job_id, "r": render_set["id"]})
    return {"job_id": job_id, "status": "queued",
            "render_generation": render_set.get("render_generation", 1),
            "forced": False}


def render_status(settings: Settings, engine: Engine, chapter_id: str, *,
                  admin: bool = False, lite: bool = False) -> tuple[int, dict]:
    """``(200, manifest)`` when a manifest exists, else ``(202, pending-state)``.

    ``lite`` projects the manifest to the fields a player needs (no per-segment text),
    which matters when a chapter has thousands of segments and the link is slow.

    The pending body includes the render job's state and error. Without them a failed
    render looks identical to a slow one, so clients poll until their own timeout even
    though the worker stopped minutes earlier. Operators see the raw worker error;
    everyone else sees a short, actionable sentence.
    """
    with engine.connect() as conn:
        render_set = db.active_render_set(conn, chapter_id)
        job = None
        if render_set and render_set.get("job_id"):
            try:
                job = db.get_job(conn, render_set["job_id"])
            except AabError:
                job = None
    if not render_set or not render_set["manifest_path"]:
        status = render_set["status"] if render_set else "not_started"
        job_state = job["state"] if job else None
        job_error = None
        if job:
            if job["state"] in {"failed", "cancelled", "dead"}:
                status = job["state"]
                error = job.get("error")
                if isinstance(error, dict):
                    job_error = error.get("message") or error.get("code")
                elif error:
                    job_error = str(error)
                # An unsupported language is actionable by the reader, not an opaque
                # preparation failure: show the worker's sentence to everyone.
                unsupported = (isinstance(error, dict)
                               and error.get("code") == "unsupported_language")
                if not admin and not unsupported:
                    job_error = ("This chapter couldn't be prepared. "
                                 "Try again, or upload a different file.")
            elif job["state"] == "queued":
                # A retryable failure is requeued, so do not keep reporting "failed".
                status = "queued"
        return 202, {
            "status": status,
            "progress": render_set["progress"] if render_set else 0,
            "total": render_set["total"] if render_set else 0,
            "job_id": render_set["job_id"] if render_set else None,
            "job_state": job_state,
            "job_error": job_error,
            "render_generation": (render_set.get("render_generation", 1)
                                  if render_set else None),
        }
    manifest_file = settings.media_dir / render_set["manifest_path"]
    if not manifest_file.exists():
        return 202, {"status": "preparing"}
    manifest = json.loads(manifest_file.read_text())
    if lite:
        manifest = {key: manifest[key] for key in LITE_MANIFEST_KEYS if key in manifest}
    return 200, manifest


def generate_book(engine: Engine, provider: TTSProvider, book_id: str, *,
                  requested_by: str | None = None, admin: bool = False) -> dict:
    """Queue renders for a book, stopping at the shared-model chapter allowance.

    Chapters already counted in the rolling window stay free to retry; new ones consume
    a slot. Anything left over is reported as deferred so the client can explain when
    the next slot opens instead of silently doing nothing.
    """
    with engine.begin() as conn:
        db.get_work(conn, book_id)
        # Queue only chapters whose body has been ingested; a book may still be
        # streaming in. The client can call again for the rest, and generate is
        # idempotent, so nothing is queued twice.
        revision = db.latest_revision(conn, book_id)
        chapters = (db.list_chapters_for_revision(conn, revision["id"])
                    if revision else [])
        counts = db.chapter_segment_counts(conn, revision["id"]) if revision else {}
        chapters = [chapter for chapter in chapters
                    if counts.get(chapter["id"], 0) > 0]
        allowance = None
        if requested_by:
            db.lock_user(conn, requested_by)
            quota_service.require_book_slot(conn, requested_by, book_id, admin=admin)
            allowance = quota_service.chapter_allowance(
                conn, requested_by, admin=admin)
        queued = 0
        deferred = 0
        for chapter in chapters:
            render_set = db.get_or_create_render_set(
                conn, chapter_id=chapter["id"], revision_id=chapter["revision_id"],
                policy_version=POLICY_VERSION, model_family=provider.model_id,
            )
            if render_set["status"] in {"ready", "ready_with_gaps"}:
                continue
            if allowance is not None and chapter["id"] not in allowance["counted"]:
                if allowance["remaining"] <= 0:
                    deferred += 1
                    continue
                allowance["remaining"] -= 1
            job_id, created = db.enqueue(
                conn, kind="tts.chapter", target_type="render_set",
                target_id=render_set["id"], priority=50,
                idempotency_key=f"tts:{render_set['id']}:"
                                f"{render_set.get('render_generation', 1)}",
                requested_by=requested_by,
            )
            conn.execute(text("UPDATE render_sets SET job_id = :j WHERE id = :r"),
                         {"j": job_id, "r": render_set["id"]})
            queued += int(created)
    resets_at = allowance["resets_at"] if allowance else None
    if deferred and resets_at is None:
        # Nothing counted before this call, so the next slot opens one window from now.
        resets_at = utcnow() + db.CHAPTER_QUOTA_WINDOW
    return {"chapters": len(chapters), "jobs_created": queued,
            "deferred": deferred,
            "chapter_resets_at": quota_service.as_utc(resets_at)}


def job_status(engine: Engine, job_id: str, *, admin: bool = False) -> dict:
    with engine.connect() as conn:
        job = db.get_job(conn, job_id)
    error = job["error"]
    unsupported = (isinstance(error, dict)
                   and error.get("code") == "unsupported_language")
    if error and not admin and not unsupported:
        error = {"code": "preparation_failed",
                 "message": "This chapter couldn't be prepared. Try again."}
    return {
        "id": job["id"], "kind": job["kind"], "state": job["state"],
        "progress": job["progress"], "total": job["total"],
        "error": error,
    }


def unknown_chapter(chapter_id: str) -> NotFound:
    return NotFound("chapter not found")
