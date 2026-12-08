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
from .metrics_server import start_metrics_server

log = logging.getLogger("aab.worker")


def _with_request_user(handler):
    """Bind the job's requester for per-user LLM routing, then clear it."""
    def wrapped(engine, job, settings):
        with llm_registry.request_user(job.get("requested_by")):
            handler(engine, job, settings)
    return wrapped


HANDLERS = {
    "ingest.revision": _with_request_user(ingest.handle),
    "tts.chapter": _with_request_user(tts.handle),
    "catalogue.import": _with_request_user(catalogue.handle),
    "export.m4b": _with_request_user(export.handle),
}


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
        if not worked:
            time.sleep(1.0)
    log.info("worker.stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
