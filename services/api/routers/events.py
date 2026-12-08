"""Live activity for the signed-in user's interface.

One feed covers everything the worker does for a caller: book ingestion, chapter
audio generation and catalogue imports. The web app consumes it as Server-Sent
Events; React Native (which has no EventSource) polls the same data with a cursor.
Both read the ``jobs`` table, so no extra infrastructure is needed on SQLite or
PostgreSQL and a reconnecting client never misses a terminal state.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool

import aab_db as db
from aab_core import utcnow
from services.api.dependencies import Caller, get_engine, require_writer
from services.api.schemas.events import LiveEvent, LiveEventBatch

router = APIRouter(tags=["events"])

POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 15.0
BATCH_LIMIT = 200

_FRIENDLY_FAILURE = "This book couldn't be prepared. Try again or use another file."


def _event(row: dict, *, admin: bool) -> dict:
    error = row.get("error")
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    if error and not admin:
        error = _FRIENDLY_FAILURE
    return {
        "id": row["id"], "kind": row["kind"], "state": row["state"],
        "progress": int(row.get("progress") or 0), "total": int(row.get("total") or 0),
        "target_type": row["target_type"], "target_id": row["target_id"],
        "updated_at": row["updated_at"],
        "error": str(error) if error else None,
    }


def _poll(engine: Engine, since: datetime, caller: Caller) -> list[dict]:
    with engine.connect() as conn:
        rows = db.changed_jobs(conn, since=since,
                               user_id=None if caller.admin else caller.user_id,
                               limit=BATCH_LIMIT)
    return [_event(row, admin=caller.admin) for row in rows]


def _cursor(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def parse_since(raw: str | None) -> datetime:
    """Client cursor (ISO instant) or a short lookback, so nothing recent is replayed."""
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    # A client starting without a cursor should still catch work that just began.
    return utcnow() - timedelta(seconds=2)


async def _stream(engine: Engine, caller: Caller, request: Request,
                  since: datetime):
    last_beat = time.monotonic()
    yield "retry: 3000\n\n"
    while True:
        if await request.is_disconnected():
            return
        events = await run_in_threadpool(_poll, engine, since, caller)
        for event in events:
            since = event["updated_at"]
            payload = {**event, "updated_at": _cursor(event["updated_at"]).isoformat()}
            yield f"event: job\ndata: {json.dumps(payload)}\n\n"
        now = time.monotonic()
        if now - last_beat >= HEARTBEAT_SECONDS:
            last_beat = now
            yield ": keep-alive\n\n"
        await asyncio.sleep(POLL_SECONDS)


@router.get("/events")
async def stream_events(request: Request,
                        since: str | None = Query(None, max_length=64),
                        caller: Caller = Depends(require_writer),
                        engine: Engine = Depends(get_engine)) -> StreamingResponse:
    """Server-Sent Events: every job change for this caller (all jobs for an admin)."""
    return StreamingResponse(
        _stream(engine, caller, request, parse_since(since)),
        media_type="text/event-stream",
        # no-transform stops the Next.js proxy from gzip-compressing the stream:
        # a compressed response buffers event frames in the browser until the
        # connection closes, which looked like "live updates never arrive".
        headers={"Cache-Control": "no-cache, no-transform",
                 "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"},
    )


@router.get("/events/poll", response_model=LiveEventBatch)
def poll_events(since: str | None = Query(None, max_length=64),
                caller: Caller = Depends(require_writer),
                engine: Engine = Depends(get_engine)) -> dict:
    """Cursor form of the stream for clients without EventSource (React Native)."""
    cursor = parse_since(since)
    events = _poll(engine, cursor, caller)
    if events:
        cursor = events[-1]["updated_at"]
    return {"events": events, "cursor": _cursor(cursor).isoformat()}
