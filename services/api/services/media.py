"""Media resolution and byte serving: path traversal guard, privacy predicate, ranges."""

from __future__ import annotations

import hmac
import mimetypes
import re
from pathlib import Path
from typing import Iterator

from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import Engine, select

import aab_db as db
from aab_core import (AabError, Forbidden, InvalidInput, NotFound, RangeNotSatisfiable,
                      Settings, sha256_hex, utcnow)
from aab_ingest import detect_format
from services.api.services import quota as quota_service
from services.api.services.books import MAX_UPLOAD

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
# A media element asks for "bytes=N-" and would otherwise receive the whole rest of the
# file. Cap how much one response sends so a seek aborts a small transfer, not a whole
# multi-hundred-MB chapter master. The browser asks for the next window as it plays.
MAX_RANGE_BYTES = 8 * 1024 * 1024
# The first window is deliberately smaller: playback only needs a few seconds of audio
# to start, and a slow uplink should not sit on a multi-MB response before the decoder
# gets anything.
FIRST_RANGE_BYTES = 512 * 1024
_RANGE_CHUNK = 64 * 1024


def resolve_media(settings: Settings, engine: Engine, path: str, *,
                  admin: bool = False, user_id: str | None = None) -> Path:
    """Resolve a media path to a file, enforcing traversal and visibility rules.

    Anonymous callers may read only audio belonging to a shareable work. Everything else —
    uploads and raw cached segments — is operator-only, because a segment can contain the
    text of a private upload.
    """
    root = settings.media_dir.resolve()
    target = (root / path).resolve()
    if not str(target).startswith(str(root)) or not target.is_file():
        raise NotFound("not found")

    if not admin:
        parts = Path(path).parts
        if len(parts) < 2 or parts[0] not in ("books", "exports"):
            raise NotFound("not found")
        with engine.connect() as conn:
            try:
                work_id = parts[1]
                if parts[0] == "exports":
                    work_id = Path(parts[1]).stem  # "bk_xxx.m4b" → "bk_xxx"
                work = db.get_work(conn, work_id)
            except AabError:
                raise NotFound("not found") from None
        if not admin and not work["shareable"] and \
                not (user_id and work.get("owner_id") == user_id):
            raise NotFound("not found")
    return target


def _range_body(target: Path, start: int, length: int) -> Iterator[bytes]:
    """Yield ``length`` bytes from ``start`` without materialising the range in memory."""
    with target.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(_RANGE_CHUNK, remaining))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk


def media_response(target: Path, range_header: str | None) -> StreamingResponse | FileResponse:
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    size = target.stat().st_size
    # Audio is immutable in practice and expensive to refetch, so let the browser keep it
    # for an hour. Other media (covers) change more often. `private` keeps shared proxies
    # and CDNs from ever serving a token-scoped response to another caller.
    max_age = 3600 if mime.startswith(("audio/", "video/")) else 300
    headers = {"Accept-Ranges": "bytes",
               "Cache-Control": f"private, max-age={max_age}"}
    if not range_header:
        return FileResponse(target, media_type=mime, headers=headers)

    match = RANGE_RE.fullmatch(range_header.strip())
    if not match:
        raise RangeNotSatisfiable("invalid range")
    first, last = match.group(1), match.group(2)
    if not first and not last:
        raise RangeNotSatisfiable("invalid range")
    if first:
        start = int(first)
        if start >= size:
            raise RangeNotSatisfiable("range not satisfiable")
        if last:
            end = min(int(last), size - 1)
            if start > end:
                raise RangeNotSatisfiable("range not satisfiable")
        else:
            window = FIRST_RANGE_BYTES if start == 0 else MAX_RANGE_BYTES
            end = min(size - 1, start + window - 1)
    else:
        # Suffix range: the last N bytes (metadata readers use a small N).
        suffix = int(last)
        if suffix <= 0:
            raise RangeNotSatisfiable("range not satisfiable")
        start = max(0, size - suffix)
        end = size - 1
    length = end - start + 1
    return StreamingResponse(
        _range_body(target, start, length), status_code=206, media_type=mime,
        headers={
            **headers,
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(length),
        })


def accept_upload(settings: Settings, engine: Engine, upload_id: str, token: str,
                  content: bytes) -> None:
    """Accept a presigned upload: validate the token, store the bytes, enqueue ingest."""
    with engine.connect() as conn:
        row = conn.execute(select(db.uploads).where(db.uploads.c.id == upload_id)) \
            .mappings().first()
        if row is None:
            raise NotFound("upload not found")
        if not row["token_hash"] or not hmac.compare_digest(
                row["token_hash"], sha256_hex(token)):
            raise NotFound("upload not found")
        if row["expires_at"] is not None and row["expires_at"] < utcnow():
            raise Forbidden("This upload link has expired. Start the upload again.")
        revision = (db.get_revision_by_work(conn, row["work_id"])
                    if row["work_id"] else None)
        if revision is not None:
            work = db.get_work(conn, revision["work_id"])
            owner_id = work.get("owner_id")
            owner_admin = bool(owner_id and db.user_role(conn, owner_id) == "admin")
            if owner_id:
                quota_service.require_book_slot(
                    conn, owner_id, work["id"], admin=owner_admin)
    if revision is None:
        raise NotFound("upload not found")

    if len(content) > MAX_UPLOAD:
        raise InvalidInput("That file is larger than 30 MB.")
    detect_format(Path(row["path"]).name, content)
    stored = Path(row["path"])
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content)
    with engine.begin() as conn:
        if owner_id:
            db.lock_user(conn, owner_id)
            quota_service.require_book_slot(
                conn, owner_id, work["id"], admin=owner_admin)
        db.update_upload(conn, upload_id, status="uploaded", size=len(content))
        db.enqueue(conn, kind="ingest.revision", target_type="revision",
                   target_id=revision["id"], priority=50,
                   idempotency_key=f"ingest:{revision['id']}",
                   requested_by=owner_id)
