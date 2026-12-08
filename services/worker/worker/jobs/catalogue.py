"""Catalogue import: fetch a remote edition, save it locally, enqueue ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

import sqlalchemy as sa

import aab_catalogue
import aab_db as db
from aab_core import AabError, NotFound, ensure_media_bytes, new_id, utcnow
from aab_ingest import language_code

log = logging.getLogger("aab.catalogue")


def _clean(value) -> str | None:
    text = str(value or "").strip()
    return text or None


def _metadata(record, payload: dict) -> tuple[str, str | None, str]:
    """Title, author and language for the work, preferring real edition metadata.

    Scanned archive.org items are often bare identifiers with no creator, so the
    catalogue card the user clicked (carried in the job payload) fills the gaps.
    """
    title = _clean(record.title)
    if not title or title == record.identifier:
        title = _clean(payload.get("title")) or title or "Untitled"
    author = _clean(record.author) or _clean(payload.get("author"))
    # The card language comes from the search hit the user chose and is often the only
    # reliable value: scanned archive.org items frequently omit a language (the adapter
    # normalises that to "en") or carry a scanner's language. The ingest worker then
    # re-checks the text itself and overrides this for non-Latin scripts.
    language = (language_code(_clean(payload.get("language")))
                or language_code(_clean(record.language)) or "en")
    return title[:500], (author[:300] if author else None), language


def handle(engine: sa.Engine, job: dict, settings) -> None:
    ensure_media_bytes(settings)
    adapter_id, _, identifier = job["target_id"].partition(":")
    adapter = aab_catalogue.get_adapter(adapter_id)
    if adapter is None:
        raise AabError(f"unknown catalogue adapter: {adapter_id}", status=404)
    record = adapter.fetch_item(identifier)
    if record is None:
        raise NotFound(
            "No public copy of this book was found. Try another edition or source.")
    if not record.source_url:
        raise AabError(f"{adapter_id}: item has no downloadable source", status=422)

    try:
        content = aab_catalogue.fetch_bytes(record.source_url)
    except aab_catalogue.CatalogueError as exc:
        if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
            raise AabError(
                "This public edition cannot be downloaded. Try another edition.",
                status=502) from exc
        raise

    upload_id = new_id("up")
    stored = settings.media_dir / "uploads" / f"{upload_id}{record.source_extension}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content)

    with engine.begin() as conn:
        owner_id = job.get("requested_by")
        title, author, language = _metadata(record, job.get("payload") or {})
        work = db.create_work(conn, title=title, author=author,
                              language=language,
                              rights_basis=record.rights_basis,
                              description=record.description,
                              owner_id=owner_id)
        revision = db.create_revision(conn, work_id=work["id"], source_path=str(stored),
                                      language=language,
                                      rights_basis=record.rights_basis,
                                      territories=record.territories,
                                      source=adapter_id,
                                      external_id=record.identifier)
        db.insert_upload(conn, upload_id=upload_id,
                         filename=f"{title or 'book'}{record.source_extension}",
                         path=str(stored), size=len(content), work_id=work["id"])
        # An import is an explicit request to add the book, so it lands on the
        # importer's shelf immediately; the card shows its ingest status.
        if owner_id:
            db.add_library_entry(conn, user_id=owner_id, work_id=work["id"])
        db.enqueue(conn, kind="ingest.revision", target_type="revision",
                   target_id=revision["id"], priority=50,
                   idempotency_key=f"ingest:{revision['id']}",
                   requested_by=owner_id)
        db.set_connector_health(conn, adapter_id, "ok", last_run_at=utcnow())
        db.record_audit(conn, actor="catalogue", action="book.catalogue_import",
                        target_type="work", target_id=work["id"],
                        after={"identifier": record.identifier, "adapter": adapter_id})
    _cache_cover(engine, settings, work, record.cover_url)
    log.info("imported %s %s as %s", adapter_id, identifier, work["id"])


COVER_MAX_BYTES = 8 * 1024 * 1024


def _cache_cover(engine: sa.Engine, settings, work: dict, cover_url: str | None) -> None:
    """Download a catalogue cover once; a missing image never fails the import."""
    if not cover_url:
        return
    try:
        data = aab_catalogue.fetch_bytes(cover_url)
    except Exception:  # noqa: BLE001 - best effort, never fail the import
        log.info("cover unavailable for %s", work["id"], exc_info=True)
        return
    if not data or len(data) > COVER_MAX_BYTES:
        return
    # Provider URLs often have no suffix (archive.org/services/img/...), so trust the
    # bytes rather than the URL.
    ext = aab_catalogue.IMAGE_SUFFIX.get(aab_catalogue.sniff_image(data) or "")
    if not ext:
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
