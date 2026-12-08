"""Worker entrypoint: a loop, a signal handler, and a job registry."""

from __future__ import annotations

import logging
import signal
import sys
import time

import aab_metrics
from aab_core import Settings
from aab_db import init_db, make_engine, requeue_stale
from aab_jobs import drain, request_stop, run_once
from aab_llm import registry as llm_registry

from . import killswitch
from .jobs import catalogue, export, ingest, tts
from .jobs.common import providers_loaded, release_providers
from .metrics_server import start_metrics_server

log = logging.getLogger("aab.worker")

# Idle roll-down bookkeeping. The timer only moves when a TTS job is claimed or ends,
# never per request, so a busy queue keeps the model warm and a quiet one releases it
# once, after the configured window.
_tts_idle_since = time.monotonic()
_tts_released = False


def _mark_tts_activity() -> None:
    global _tts_idle_since, _tts_released
    _tts_idle_since = time.monotonic()
    _tts_released = False


def _track_tts(handler):
    """Record TTS activity (and the rendering state) around a TTS job."""

    def wrapped(engine, job, settings):
        aab_metrics.set_gauge("aab_worker_state", value=2,
                              help_text="Worker state: 0 cold, 1 warm, 2 rendering")
        try:
            return handler(engine, job, settings)
        finally:
            _mark_tts_activity()
            aab_metrics.set_gauge("aab_worker_state", value=1,
                                  help_text="Worker state: 0 cold, 1 warm, 2 rendering")

    return wrapped


def _with_request_user(handler):
    """Bind the job's requester for per-user LLM routing, then clear it."""
    def wrapped(engine, job, settings):
        with llm_registry.request_user(job.get("requested_by")):
            handler(engine, job, settings)
    return wrapped


HANDLERS = {
    "ingest.revision": _with_request_user(ingest.handle),
    "tts.chapter": _with_request_user(_track_tts(tts.handle)),
    "catalogue.import": _with_request_user(catalogue.handle),
    "export.m4b": _with_request_user(export.handle),
}


def _process_rss_bytes() -> int:
    try:
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _publish_worker_gauges() -> None:
    aab_metrics.set_gauge("aab_worker_rss_bytes", value=_process_rss_bytes(),
                          help_text="Worker process resident memory in bytes")
    aab_metrics.set_gauge("aab_worker_model_loaded", value=providers_loaded(),
                          help_text="TTS providers currently resident in the worker")


def _roll_down(settings: Settings, *, allow_exit: bool) -> bool:
    """Release idle TTS models and optionally exit for a cold restart.

    Returns True when the worker should stop; the supervisor (systemd, compose)
    starts a fresh, cold process, which is the only way to guarantee ONNX arena
    memory goes back to the OS.
    """
    global _tts_released
    idle_for = time.monotonic() - _tts_idle_since
    # Exiting is only worth a restart when this process actually held a model: a worker
    # that never loaded one has nothing to reclaim and must not restart in a loop.
    if (allow_exit and settings.worker_idle_exit_seconds > 0
            and idle_for >= settings.worker_idle_exit_seconds
            and (_tts_released or providers_loaded())):
        log.info("idle %.0fs: exiting so the supervisor restarts a cold worker",
                 idle_for)
        return True
    if (settings.worker_idle_unload_seconds > 0 and not _tts_released
            and idle_for >= settings.worker_idle_unload_seconds):
        released = release_providers()
        _tts_released = True
        if released:
            log.info("idle %.0fs: released %d TTS provider(s)", idle_for, released)
            aab_metrics.set_gauge("aab_worker_state", value=0,
                                  help_text="Worker state: 0 cold, 1 warm, 2 rendering")
    return False


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    settings = Settings.load()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-14s %(message)s",
        datefmt="%H:%M:%S",
    )
    engine = make_engine(settings.database_url)
    init_db(engine)
    from aab_ops import run as run_preflight

    run_preflight(settings, role="worker", engine=engine)
    start_metrics_server(settings)
    with engine.begin() as conn:
        requeued = requeue_stale(conn)
    if requeued:
        log.info("requeued %d stale job(s) from a previous worker", requeued)

    if "--once" in argv:
        count = drain(engine, settings.worker_id, HANDLERS, settings)
        log.info("drained", extra={"jobs": count})
        return 0

    stopping = False

    def _stop(signum, _frame):
        nonlocal stopping
        stopping = True
        request_stop()
        log.info("signal", extra={"signal": signum})

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    log.info("worker.ready", extra={"worker": settings.worker_id})
    last_mode = "normal"
    while not stopping:
        aab_metrics.inc("aab_worker_ticks_total",
                        help_text="Worker loop iterations")
        # The 5-second gate: poll the operator brake every loop but never claim new work
        # while it is engaged. In-flight handlers raise ``Paused`` at their next check.
        current = killswitch.mode(engine, refresh=True)
        if current != "normal":
            if current != last_mode:
                log.warning("kill switch %s: provider calls paused", current)
                last_mode = current
            time.sleep(1.0)
            continue
        if last_mode != "normal":
            log.info("kill switch normal: resuming")
            last_mode = "normal"
        try:
            worked = run_once(engine, settings.worker_id, HANDLERS, settings)
        except Exception:
            aab_metrics.inc("aab_worker_loop_errors_total",
                            help_text="Worker loop exceptions")
            log.exception("loop.error")
            time.sleep(2)
            continue
        _publish_worker_gauges()
        if _roll_down(settings, allow_exit=not worked):
            break
        if not worked:
            time.sleep(1.0)
    log.info("worker.stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
