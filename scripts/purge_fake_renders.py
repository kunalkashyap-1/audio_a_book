#!/usr/bin/env python3
"""Remove cached audio that is byte-identical to the deterministic fake voice.

Before version 2.1 the router could silently fall back to ``FakeProvider`` while the
worker recorded the configured real model on the render row. Provenance alone therefore
cannot identify those rows. This tool recomputes the fake PCM for each row's text, preset
and performance and compares the asset SHA-256. Only exact matches are removed; the
default is a dry run.

Typical use::

    python scripts/purge_fake_renders.py --dry-run
    python scripts/purge_fake_renders.py --apply

After applying, rebuild the affected chapters so the cache is repopulated by a real
engine.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
from aab_core import Settings, normalise_speech_text
from aab_db.models import (assets, audio_renders, chapters, narration_segments,
                           performance_directives, revisions, voice_profiles)
from aab_providers import TTSLine, Voice
from aab_providers.fake import FakeProvider
from aab_tts import _ABBREV, speakable


def _legacy_speakable(text: str) -> str:
    """The pre-fix text form, needed to match renders created before the normalisation.

    The old boundary stripped only unspaced page markers and left typographic/Indic
    codepoints untouched.
    """
    out = normalise_speech_text(text)

    def _long(match: re.Match[str]) -> str:
        word = match.group(0)
        replacement = _ABBREV[word.lower()]
        return replacement.capitalize() if word[:1].isupper() else replacement

    for short in _ABBREV:
        out = re.sub(rf"\b{re.escape(short)}", _long, out, flags=re.IGNORECASE)
    out = out.replace("—", ", ").replace("–", ", ")
    out = re.sub(r"\[\d+\]", "", out)
    return re.sub(r"\s+", " ", out).strip()


def _candidate_texts(text: str) -> list[str]:
    values = [speakable(text), _legacy_speakable(text)]
    return list(dict.fromkeys(values))


def _candidate_presets(profile_preset: str | None, base_preset: str | None,
                       known_presets: list[str]) -> list[str]:
    values = [preset for preset in (profile_preset, base_preset) if preset]
    values.extend(known_presets)
    values.append("base_warm")
    return list(dict.fromkeys(values))


def _render_fingerprint(text: str, preset: str, emotion: str, pace: str) -> tuple[str, int, int]:
    """(sha256, byte length, duration_ms) of the fake voice for one line."""
    fake = FakeProvider()
    part = fake.synthesize(
        [TTSLine(line_id="scan", text=text, emotion=emotion, pace=pace)],
        Voice(preset_id=preset),
    )[0]
    return hashlib.sha256(part.pcm).hexdigest(), len(part.pcm), part.duration_ms


def find_fake_renders(conn) -> list[dict]:
    """Rows whose stored asset is an exact FakeProvider render."""
    base_presets = {
        work_id: preset
        for work_id, preset in conn.execute(
            sa.select(voice_profiles.c.work_id, voice_profiles.c.preset_id)
            .where(voice_profiles.c.character_id.is_(None),
                   voice_profiles.c.preset_id.is_not(None))
        ).all()
    }
    known_presets = [row[0] for row in conn.execute(
        sa.select(voice_profiles.c.preset_id)
        .where(voice_profiles.c.preset_id.is_not(None))
        .distinct()
        .order_by(voice_profiles.c.preset_id)
    ).all()]

    rows = conn.execute(
        sa.select(
            audio_renders.c.render_key, audio_renders.c.segment_id,
            audio_renders.c.asset_id, audio_renders.c.duration_ms,
            audio_renders.c.model_id, audio_renders.c.render_set_id,
            assets.c.sha256, assets.c.path, assets.c.bytes,
            narration_segments.c.text, narration_segments.c.ordinal,
            narration_segments.c.chapter_id,
            revisions.c.work_id,
            voice_profiles.c.preset_id,
            performance_directives.c.emotion, performance_directives.c.pace,
        )
        .join(assets, assets.c.id == audio_renders.c.asset_id)
        .join(narration_segments,
              narration_segments.c.id == audio_renders.c.segment_id)
        .join(chapters, chapters.c.id == narration_segments.c.chapter_id)
        .join(revisions, revisions.c.id == chapters.c.revision_id)
        .outerjoin(voice_profiles,
                   voice_profiles.c.id == audio_renders.c.voice_profile_id)
        .outerjoin(performance_directives,
                   performance_directives.c.segment_id == audio_renders.c.segment_id)
    ).mappings().all()

    matches: list[dict] = []
    for row in rows:
        emotion = row["emotion"] or "neutral"
        pace = row["pace"] or "normal"
        presets = _candidate_presets(row["preset_id"], base_presets.get(row["work_id"]),
                                     known_presets)
        matched = False
        for text in _candidate_texts(row["text"]):
            for preset in presets:
                digest, size, duration_ms = _render_fingerprint(
                    text, preset, emotion, pace)
                # Cheap size/duration prefilter keeps real (usually longer or
                # differently sampled) renders from paying for a full hash compare.
                if size != int(row["bytes"]) or duration_ms != int(row["duration_ms"]):
                    continue
                if digest == row["sha256"]:
                    matches.append({
                        "render_key": row["render_key"],
                        "segment_id": row["segment_id"],
                        "asset_id": row["asset_id"],
                        "path": row["path"],
                        "chapter_id": row["chapter_id"],
                        "ordinal": row["ordinal"],
                        "model_id": row["model_id"],
                    })
                    matched = True
                    break
            if matched:
                break
    return matches


def purge_fake_renders(conn, settings: Settings, *, apply: bool = False) -> dict:
    """Find (and optionally delete) exact fake renders. Dry-run by default."""
    matches = find_fake_renders(conn)
    result = {"found": len(matches), "deleted": 0, "files": [], "chapters": {}}
    for match in matches:
        result["chapters"][match["chapter_id"]] = (
            result["chapters"].get(match["chapter_id"], 0) + 1)
    if not apply or not matches:
        return result

    keys = [match["render_key"] for match in matches]
    conn.execute(sa.delete(audio_renders).where(audio_renders.c.render_key.in_(keys)))
    # Only delete an asset row when no surviving render still points at it.
    still_used = {
        row[0] for row in conn.execute(
            sa.select(audio_renders.c.asset_id)
            .where(audio_renders.c.asset_id.in_([m["asset_id"] for m in matches]))
        ).all()
    }
    removed_assets = [m for m in matches if m["asset_id"] not in still_used]
    if removed_assets:
        conn.execute(sa.delete(assets).where(
            assets.c.id.in_([m["asset_id"] for m in removed_assets])))
    result["deleted"] = len(matches)
    result["files"] = [m["path"] for m in removed_assets]
    for relative in result["files"]:
        path = settings.media_dir / relative
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:  # a permission problem must not hide the DB cleanup
            print(f"warning: could not delete {path}: {exc}", file=sys.stderr)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", default=True,
                       help="report matches only (default)")
    group.add_argument("--apply", action="store_true",
                       help="delete the matched rows and their audio files")
    args = parser.parse_args(argv)

    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    with engine.begin() as conn:
        result = purge_fake_renders(conn, settings, apply=args.apply)

    if result["found"] == 0:
        print("No exact fake renders found.")
        return 0
    print(f"{'Deleted' if args.apply else 'Found'} {result['found']} fake render(s) "
          f"across {len(result['chapters'])} chapter(s).")
    for chapter_id, count in sorted(result["chapters"].items()):
        print(f"  {chapter_id}: {count}")
    if args.apply:
        print(f"Removed {len(result['files'])} asset file(s). Rebuild the listed chapters.")
    else:
        print("Dry run only. Re-run with --apply to delete, then rebuild the chapters.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
