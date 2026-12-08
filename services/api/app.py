"""Application factory. ``services.api.main:app`` is the uvicorn entrypoint.

The factory takes ``Settings`` explicitly so tests can build isolated instances; nothing
reads ambient configuration outside ``Settings.load()``.
"""

from __future__ import annotations

import gc
import logging
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI

import aab_db as db
from aab_core import Settings
from services.api.errors import install_error_handlers
from services.api.middleware import install_middlewares
from services.api.routers import (admin, auth, books, catalogue, chapters, events,
                                  jobs, library, me, media, meta, web)

REPO_ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("aab.api")

API_PREFIXES = ("/api/v1", "/api")   # v1 is canonical; /api stays as a stable alias.

IDLE_REAP_INTERVAL_SECONDS = 15.0


def _release_idle_provider(app: FastAPI) -> bool:
    """Close the TTS engine after an idle period so a 4 GB host gets the memory back.

    Same window as the worker (``AAB_WORKER_IDLE_UNLOAD_SECONDS``, 0 disables it).
    Measured on a Pi, closing the ONNX sessions does not return their arena to the OS,
    so the reaper exits the process afterwards: systemd restarts a cold API, and the
    provider is rebuilt lazily by the next request that needs speech.
    """
    provider = getattr(app.state, "provider", None)
    if provider is None:
        return False
    try:
        provider.close()
    except Exception:  # pragma: no cover - a broken close must not kill the reaper
        pass
    finally:
        app.state.provider = None
        app.state.tts_key = None
    gc.collect()
    return True


def _start_idle_reaper(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    if settings.worker_idle_unload_seconds <= 0:
        return

    def loop() -> None:
        while True:
            time.sleep(IDLE_REAP_INTERVAL_SECONDS)
            idle_for = time.monotonic() - getattr(app.state, "last_activity",
                                                  time.monotonic())
            if idle_for < app.state.settings.worker_idle_unload_seconds:
                continue
            released = _release_idle_provider(app)
            if not released:
                continue
            log.info("idle %.0fs: released the TTS engine; exiting for a cold restart",
                     idle_for)
            # Only a fresh process is guaranteed to give ONNX arena memory back to
            # the OS. systemd's Restart=always brings the API back cold in ~1 s.
            os._exit(0)

    app.state.last_activity = time.monotonic()
    threading.Thread(target=loop, name="api-idle-reaper", daemon=True).start()


def create_app(settings: Settings | None = None, *, preflight: bool = False) -> FastAPI:
    settings = settings or Settings.load()
    engine = db.make_engine(settings.database_url)
    db.init_db(engine)
    if preflight:
        # Import here so the test suite never pays for startup checks it does not assert.
        from aab_ops import run as run_preflight

        run_preflight(settings, role="api", engine=engine)

    app = FastAPI(
        title="Open Audio Book",
        version="0.2.0",
        description="Turns books into multi-character audiobooks, with a shared render cache.",
    )
    app.state.settings = settings
    app.state.engine = engine
    # The TTS engine is heavy (hundreds of MB) and only needed when a request needs
    # speech. Build it lazily so a cold restart after the idle reaper stays cheap and
    # the idle footprint is just the API process.
    app.state.provider = None
    app.state.tts_key = None
    app.state.web_index = REPO_ROOT / "apps" / "web" / "index.html"
    _start_idle_reaper(app)

    install_error_handlers(app)

    shared = [meta.router, books.router, chapters.router, jobs.router, catalogue.router]
    for router in shared:
        app.include_router(router, prefix="/api/v1")
        app.include_router(router, prefix="/api")
    # Auth and library are Phase B (account-scoped): canonical v1 only.
    app.include_router(auth.router, prefix="/api/v1/auth")
    app.include_router(me.router, prefix="/api/v1/me")
    app.include_router(library.router, prefix="/api/v1/library")
    # Admin is Phase D: canonical v1 only, every route gated by require_admin.
    app.include_router(admin.router, prefix="/api/v1/admin")
    # Live activity (SSE + cursor polling) for the signed-in user's interface.
    app.include_router(events.router, prefix="/api/v1")
    # The catalogue has two shapes: paginated on v1, the original bare list on the alias.
    app.include_router(books.list_v1, prefix="/api/v1")
    app.include_router(books.list_legacy, prefix="/api")

    app.include_router(media.router)   # /media is unversioned: URLs live in manifests.
    app.include_router(web.router)     # static player until the Next.js app takes over

    install_middlewares(app)
    return app
