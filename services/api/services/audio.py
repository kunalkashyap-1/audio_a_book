"""Render use cases: request a chapter render, read render status, generate a whole book.

Idempotency lives here: requesting audio for an already-rendered or in-flight chapter
creates nothing, and a failed job is requeued rather than duplicated.
"""

from __future__ import annotations

import json

from sqlalchemy import Engine, text

import aab_db as db
from aab_core import AabError, Conflict, NotFound, Settings
from aab_providers import TTSProvider
from aab_tts import POLICY_VERSION


def chapter_work(engine: Engine, chapter_id: str) -> dict:
    """The work a chapter belongs to. Raises ``NotFound`` for an unknown chapter."""
    with engine.connect() as conn:
        db.get_chapter(conn, chapter_id)          # 404 for an unknown id
        return dict(db.work_for_chapter(conn, chapter_id))


def request_render(engine: Engine, provider: TTSProvider, chapter_id: str, *,
                   force: bool = False, reason: str | None = None,
                   actor: str = "system") -> dict:
    """Queue a chapter render, optionally only when its voices actually changed.

    ``force`` is a voice-staleness check, not a blind rebuild: when the render set's
    stored voice hash already matches the chapter's current assignments, the ready audio
    is returned and no job is created. A changed speaker, a re-picked voice or a new
    profile revision starts a new generation.
    """
    with engine.connect() as conn:
        chapter = db.get_chapter(conn, chapter_id)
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
        if ready and not force:
            return {
                "job_id": render_set["job_id"], "status": render_set["status"],
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if force and ready and render_set.get("voice_hash") == current_hash:
            return {
                "job_id": render_set["job_id"], "status": render_set["status"],
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if live_job and live_job["state"] in {"queued", "running"}:
            return {
                "job_id": live_job["id"], "status": "rendering",
                "progress": render_set["progress"], "total": render_set["total"],
                "render_generation": render_set.get("render_generation", 1),
                "forced": False,
            }
        if force and ready:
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
                job_id, _created = db.enqueue(
                    conn, kind="tts.chapter", target_type="render_set",
                    target_id=render_set["id"], priority=10,
                    idempotency_key=f"tts:{render_set['id']}:{generation}", total=0,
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
                    reason=reason or "voice assignment changed")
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
        job_id, _created = db.enqueue(
            conn, kind="tts.chapter", target_type="render_set",
            target_id=render_set["id"], priority=10,
            idempotency_key=f"tts:{render_set['id']}:"
                            f"{render_set.get('render_generation', 1)}", total=0,
        )
        conn.execute(text("UPDATE render_sets SET job_id = :j WHERE id = :r"),
                     {"j": job_id, "r": render_set["id"]})
    return {"job_id": job_id, "status": "queued",
            "render_generation": render_set.get("render_generation", 1),
            "forced": False}


def render_status(settings: Settings, engine: Engine, chapter_id: str) -> tuple[int, dict]:
    """``(200, manifest)`` when a manifest exists, else ``(202, pending-state)``.

    The pending body includes the render job's state and error. Without them a failed
    render looks identical to a slow one, so clients poll until their own timeout even
    though the worker stopped minutes earlier.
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
    return 200, json.loads(manifest_file.read_text())


def generate_book(engine: Engine, provider: TTSProvider, book_id: str) -> dict:
    with engine.connect() as conn:
        db.get_work(conn, book_id)
        # Queue only chapters whose body has been ingested; a book may still be
        # streaming in. The client can call again for the rest, and generate is
        # idempotent, so nothing is queued twice.
        revision = db.latest_revision(conn, book_id)
        chapters = (db.list_chapters_for_revision(conn, revision["id"])
                    if revision else [])
        counts = db.chapter_segment_counts(conn, revision["id"]) if revision else {}
    chapters = [chapter for chapter in chapters if counts.get(chapter["id"], 0) > 0]
    queued = 0
    for chapter in chapters:
        with engine.begin() as conn:
            render_set = db.get_or_create_render_set(
                conn, chapter_id=chapter["id"], revision_id=chapter["revision_id"],
                policy_version=POLICY_VERSION, model_family=provider.model_id,
            )
            if render_set["status"] in {"ready", "ready_with_gaps"}:
                continue
            job_id, created = db.enqueue(
                conn, kind="tts.chapter", target_type="render_set",
                target_id=render_set["id"], priority=50,
                idempotency_key=f"tts:{render_set['id']}:"
                                f"{render_set.get('render_generation', 1)}",
            )
            conn.execute(text("UPDATE render_sets SET job_id = :j WHERE id = :r"),
                         {"j": job_id, "r": render_set["id"]})
            queued += int(created)
    return {"chapters": len(chapters), "jobs_created": queued}


def job_status(engine: Engine, job_id: str) -> dict:
    with engine.connect() as conn:
        job = db.get_job(conn, job_id)
    return {
        "id": job["id"], "kind": job["kind"], "state": job["state"],
        "progress": job["progress"], "total": job["total"],
        "error": job["error"],
    }


def unknown_chapter(chapter_id: str) -> NotFound:
    return NotFound("chapter not found")
