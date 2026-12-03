"""Catalogue import: fetch a remote edition, save it locally, enqueue ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

import sqlalchemy as sa

import aab_catalogue
import aab_db as db
from aab_core import AabError, new_id, utcnow

log = logging.getLogger("aab.catalogue")


def handle(engine: sa.Engine, job: dict, settings) -> None:
    adapter_id, _, identifier = job["target_id"].partition(":")
    adapter = aab_catalogue.get_adapter(adapter_id)
    if adapter is None:
        raise AabError(f"unknown catalogue adapter: {adapter_id}", status=404)
    record = adapter.fetch_item(identifier)
    if record is None:
        raise AabError(f"{adapter_id}: item not found: {identifier}", status=404)
    if not record.source_url:
        raise AabError(f"{adapter_id}: item has no downloadable source", status=422)

    content = aab_catalogue.fetch_bytes(record.source_url)

    upload_id = new_id("up")
    stored = settings.media_dir / "uploads" / f"{upload_id}{record.source_extension}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content)

    with engine.begin() as conn:
        work = db.create_work(conn, title=record.title, author=record.author,
                              language=record.language or "en",
                              rights_basis=record.rights_basis,
                              description=record.description)
        revision = db.create_revision(conn, work_id=work["id"], source_path=str(stored),
                                      language=record.language or "en",
                                      rights_basis=record.rights_basis,
                                      territories=record.territories)
        db.insert_upload(conn, upload_id=upload_id,
                         filename=f"{record.title or 'book'}{record.source_extension}",
                         path=str(stored), size=len(content), work_id=work["id"])
        db.enqueue(conn, kind="ingest.revision", target_type="revision",
                   target_id=revision["id"], priority=50,
                   idempotency_key=f"ingest:{revision['id']}")
        db.set_connector_health(conn, adapter_id, "ok", last_run_at=utcnow())
        db.record_audit(conn, actor="catalogue", action="book.catalogue_import",
                        target_type="work", target_id=work["id"],
                        after={"identifier": record.identifier, "adapter": adapter_id})
    _cache_cover(engine, settings, work, record.cover_url)
    log.info("imported %s %s as %s", adapter_id, identifier, work["id"])


COVER_SUFFIXES = {".jpg": ".jpg", ".jpeg": ".jpg", ".png": ".png",
                  ".gif": ".gif", ".webp": ".webp"}
COVER_MAX_BYTES = 8 * 1024 * 1024


def _cache_cover(engine: sa.Engine, settings, work: dict, cover_url: str | None) -> None:
    """Download a catalogue cover once; a missing image never fails the import."""
    if not cover_url:
        return
    suffix = Path(cover_url.split("?", 1)[0]).suffix.lower()
    ext = COVER_SUFFIXES.get(suffix)
    if not ext:
        return
    try:
        data = aab_catalogue.fetch_bytes(cover_url)
    except Exception:  # noqa: BLE001 - best effort, never fail the import
        log.info("cover unavailable for %s", work["id"], exc_info=True)
        return
    if not data or len(data) > COVER_MAX_BYTES:
        return
    target = settings.media_dir / "books" / work["id"] / f"cover{ext}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError:
        log.info("could not cache catalogue cover for %s", work["id"], exc_info=True)
        return
    with engine.begin() as conn:
        db.set_work_cover(conn, work["id"], f"/media/books/{work['id']}/cover{ext}")
