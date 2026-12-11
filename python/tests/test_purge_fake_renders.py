"""The purge tool must remove exact fake renders and nothing else."""

from __future__ import annotations

import hashlib
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
from aab_jobs import drain
from services.worker.worker.main import HANDLERS
from test_pipeline import render_chapter, seed_book

from scripts.purge_fake_renders import find_fake_renders, purge_fake_renders

TEXT = "Chapter One\n\nHello world.\n\nAnother line.\n"


def _render_fake_chapter(engine, settings, tmp_path: Path) -> tuple[list[dict], dict]:
    source = tmp_path / "purge.txt"
    source.write_text(TEXT)
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        fake_rows = conn.execute(
            sa.select(db.audio_renders.c.render_key, db.audio_renders.c.segment_id,
                      db.audio_renders.c.asset_id, db.assets.c.path)
            .join(db.assets, db.assets.c.id == db.audio_renders.c.asset_id)
        ).mappings().all()
    return [dict(row) for row in fake_rows], chapter


def _insert_real_render(engine, settings, segment_id: str) -> str:
    """A render whose PCM is not the deterministic fake voice."""
    pcm = b"\x01\x00" * 24000
    digest = hashlib.sha256(pcm).hexdigest()
    relative = f"segments/zz/{digest}.wav"
    path = settings.media_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + pcm)
    with engine.begin() as conn:
        asset_id = db.insert_asset(
            conn, kind="audio_segment", path=relative,
            sha256=digest, size=len(pcm), mime="audio/wav", duration_ms=1000)
        db.insert_render(
            conn, render_key="rk1_real_purge_test", segment_id=segment_id,
            asset_id=asset_id, voice_profile_id="vp_test", voice_profile_rev=1,
            model_id="supertonic-3", model_version="3", render_set_id="rs_test",
            duration_ms=1000)
    return relative


def test_purge_matches_only_exact_fake_renders(engine, settings, tmp_path) -> None:
    fake_rows, chapter = _render_fake_chapter(engine, settings, tmp_path)
    assert len(fake_rows) >= 2
    real_relative = _insert_real_render(engine, settings, fake_rows[0]["segment_id"])

    with engine.connect() as conn:
        matches = find_fake_renders(conn)
    matched_keys = {match["render_key"] for match in matches}
    assert {row["render_key"] for row in fake_rows} <= matched_keys
    assert "rk1_real_purge_test" not in matched_keys

    with engine.begin() as conn:
        result = purge_fake_renders(conn, settings, apply=False)
    assert result["found"] >= len(fake_rows)
    assert result["deleted"] == 0
    assert result["chapters"][chapter["id"]] == len(fake_rows)

    with engine.connect() as conn:
        paths = {
            row["asset_id"]: row["path"] for row in fake_rows
        }
    with engine.begin() as conn:
        result = purge_fake_renders(conn, settings, apply=True)
    assert result["deleted"] == result["found"]
    for relative in paths.values():
        assert not (settings.media_dir / relative).exists()
    assert (settings.media_dir / real_relative).exists()

    with engine.connect() as conn:
        remaining = {
            row[0] for row in conn.execute(
                sa.select(db.audio_renders.c.render_key)).all()
        }
    assert remaining == {"rk1_real_purge_test"}

    with engine.begin() as conn:
        again = purge_fake_renders(conn, settings, apply=True)
    assert again["found"] == 0
