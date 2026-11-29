"""Export a work as a single M4B: wait for chapters, then build the file."""

from __future__ import annotations

import logging

import sqlalchemy as sa

import aab_db as db
from aab_audio.m4b import build_m4b

log = logging.getLogger("aab.export")


def handle(engine: sa.Engine, job: dict, settings) -> None:
    work_id = job["target_id"]
    with engine.connect() as conn:
        work = db.get_work(conn, work_id)
        chapters = db.list_chapters(conn, work_id)
        render_sets = [db.active_render_set(conn, chapter["id"]) for chapter in chapters]

    if not chapters:
        raise RuntimeError("work has no chapters")
    if any(rs is None or rs["status"] != "ready" for rs in render_sets):
        raise RuntimeError("not all chapters are rendered yet")

    out_base = settings.media_dir / "exports" / work_id
    out_base.parent.mkdir(parents=True, exist_ok=True)
    path = build_m4b(work_id, settings.media_dir, out_base)
    log.info("exported %s to %s", work_id, path)
