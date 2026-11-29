"""Chapter use cases: BookBrain chapter summaries (B-7)."""

from __future__ import annotations

from sqlalchemy import Engine

import aab_db as db
from aab_core import NotFound


def chapter_summary(engine: Engine, chapter_id: str) -> dict:
    """The stored chapter summary, or null when the revision has none recorded."""
    with engine.connect() as conn:
        db.get_chapter(conn, chapter_id)  # 404 for unknown chapters
        rows = db.list_chapter_summaries(conn, chapter_id=chapter_id)
    if not rows:
        return {"chapter_id": chapter_id, "summary": None}
    return {"chapter_id": chapter_id, "summary": rows[0]["text"]}


def chapter_segments(engine: Engine, chapter_id: str) -> dict:
    """Segments of a chapter with speaker attribution (B-4 states, text hashes for corrections)."""
    with engine.connect() as conn:
        db.get_chapter(conn, chapter_id)  # 404 for unknown chapters
        rows = db.chapter_segments(conn, chapter_id)
    return {"segments": [
        {"segment_id": row["id"], "kind": row["kind"], "text": row["text"],
         "speaker_kind": row["speaker_kind"], "character_id": row["character_id"],
         "text_hash": row["text_hash"], "attribution_state": row["attribution_state"]}
        for row in rows
    ]}
