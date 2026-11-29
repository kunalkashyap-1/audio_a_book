"""M4B export: concatenate chapter masters with chapter markers into one file.

Requires ffmpeg (the dev stack requires it for AAC masters anyway). Chapter boundaries
come from the chapter dirs' manifests; titles default to "Chapter N".
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from aab_audio import duration_ms, _run


def _chapter_master(chapter_dir: Path, manifest: dict, media_dir: Path) -> Path | None:
    """The master the manifest points at, falling back to the pre-generation filename.

    A forced re-render publishes generation-specific masters (``master-g2.m4a``) and points
    the manifest at the new one. Reading the manifest keeps export tied to the audio the
    API currently serves instead of to whichever file happens to sort first.
    """
    url = manifest.get("master_url")
    if isinstance(url, str) and url.startswith("/media/"):
        candidate = media_dir / url.removeprefix("/media/")
        if candidate.exists():
            return candidate
    legacy = chapter_dir / "master.m4a"
    return legacy if legacy.exists() else None


def build_m4b(work_id: str, media_dir: Path, out_base: Path) -> Path:
    """Build ``out_base.m4b`` from the masters recorded in each chapter manifest."""
    chapters_dir = media_dir / "books" / work_id / "chapters"
    items: list[tuple[str, Path]] = []
    for chapter_dir in sorted(chapters_dir.iterdir()):
        if not chapter_dir.is_dir():
            continue
        title = f"Chapter {chapter_dir.name}"
        manifest: dict = {}
        manifest_path = chapter_dir / "manifest.json"
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text())
                title = manifest.get("chapter_title") or title
            except json.JSONDecodeError:
                manifest = {}
        master = _chapter_master(chapter_dir, manifest, media_dir)
        if master is None:
            continue
        items.append((title, master))
    if not items:
        raise RuntimeError("no rendered masters available for export")

    out_base.parent.mkdir(parents=True, exist_ok=True)
    out = out_base.with_suffix(".m4b")

    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required for M4B export")

    with tempfile.TemporaryDirectory(dir=out_base.parent) as tmp:
        tmpdir = Path(tmp)
        lines: list[str] = []
        for _, master in items:
            lines.append(f"file '{master.resolve()}'")
        list_file = tmpdir / "list.txt"
        list_file.write_text("\n".join(lines))

        chapters_file = tmpdir / "chapters.txt"
        meta: list[str] = [";FFMETADATA1"]
        cursor = 0
        for i, (title, master) in enumerate(items):
            end = cursor + duration_ms(master)
            meta.append(f"[CHAPTER{i + 1:03d}]")
            meta.append("TIMEBASE=1/1000")
            meta.append(f"START={cursor}")
            meta.append(f"END={end}")
            meta.append(f"title={title}")
            cursor = end
        chapters_file.write_text("\n".join(meta) + "\n")

        _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
              "-i", str(list_file), "-i", str(chapters_file), "-map", "0:a",
              "-map_chapters", "1", "-c", "copy", "-movflags", "+faststart",
              str(out)])
    return out
