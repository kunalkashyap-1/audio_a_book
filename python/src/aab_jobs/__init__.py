"""Job policy: claim, lease, retry, dispatch. Storage lives in ``aab_db``."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import sqlalchemy as sa

import aab_metrics
from aab_core import AabError, Paused, Settings, utcnow
from aab_db import (claim_job, fail_job, finish_job, get_job, renew_job,
                    requeue_job, requeue_stale)
from aab_providers import ProviderError

log = logging.getLogger("aab.jobs")

Handler = Callable[[sa.Engine, dict, Settings], None]

# A job's lease is renewed from a daemon thread while the handler runs, so a multi-hour
# ingest is never requeued underneath itself. A stop request is cooperative: handlers call
# ``check_cancelled()`` between chapters and the job is requeued instead of being failed.
_LEASE_SECONDS = 60
_STOP = threading.Event()
# Set when a handler hits an engaged kill switch; ``drain`` stops instead of re-claiming
# the same paused job forever.
_PAUSED = False


class JobCancelled(Exception):
    """Raised inside a handler when the worker has been asked to stop."""


class JobPaused(Exception):
    """Raised inside a handler when an operator paused this specific job."""


def request_stop() -> None:
    _STOP.set()


def stop_requested() -> bool:
    return _STOP.is_set()


def check_cancelled() -> None:
    if _STOP.is_set():
        raise JobCancelled("worker shutdown requested")


def check_paused(engine: sa.Engine, job_id: str) -> None:
    """Cooperative pause point: handlers call this between safe units of work."""
    try:
        with engine.connect() as conn:
            job = get_job(conn, job_id)
    except Exception:  # a deleted job or a transient DB error must not kill the render
        return
    if job.get("state") == "paused":
        raise JobPaused(job_id)


def _start_heartbeat(engine: sa.Engine, job_id: str, worker_id: str,
                     stop: threading.Event) -> threading.Thread:
    def loop() -> None:
        while not stop.wait(_LEASE_SECONDS):
            try:
                with engine.begin() as conn:
                    # Renew first: only then is this job's lease fresh enough that
                    # requeueing expired ones cannot touch it. While a long job runs
                    # the main loop cannot call run_once, so this is the only place
                    # that frees a crashed worker's job during that time.
                    if renew_job(conn, job_id, worker_id):
                        requeue_stale(conn)
            except Exception:  # pragma: no cover - a lost lease is reported by requeue_stale
                log.debug("lease renewal failed for %s", job_id, exc_info=True)

    thread = threading.Thread(target=loop, name=f"lease-{job_id}", daemon=True)
    thread.start()
    return thread


def run_once(engine: sa.Engine, worker_id: str, handlers: dict[str, Handler],
             settings: Settings) -> bool:
    """Claim and execute one job. Returns False when the queue is empty."""
    if _STOP.is_set():
        return False
    with engine.begin() as conn:
        requeue_stale(conn)
        job = claim_job(conn, worker_id)
    if job is None:
        return False

    handler = handlers.get(job["kind"])
    if handler is None:
        with engine.begin() as conn:
            fail_job(conn, job["id"], code="unknown_kind",
                     message=f"no handler for {job['kind']}", retryable=False)
        return True

    aab_metrics.inc("aab_worker_jobs_handled_total", {"kind": job["kind"]},
                    help_text="Jobs handled by the worker, by kind")
    started = time.monotonic()
    log.info("start  %s %s", job["kind"], job["id"])
    heartbeat_stop = threading.Event()
    _start_heartbeat(engine, job["id"], worker_id, heartbeat_stop)
    try:
        handler(engine, job, settings)
    except JobCancelled:
        with engine.begin() as conn:
            requeue_job(conn, job["id"], reason="worker shutdown")
        log.info("requeue %s %s (shutdown)", job["kind"], job["id"])
    except JobPaused:
        # The API already set the row to paused and released its lease. The rendered
        # segments are cached, so resuming continues where this stopped.
        log.info("pause  %s %s (operator)", job["kind"], job["id"])
    except Paused as exc:
        global _PAUSED
        _PAUSED = True
        with engine.begin() as conn:
            requeue_job(conn, job["id"], reason=f"provider paused: {exc}")
        log.info("requeue %s %s (paused: %s)", job["kind"], job["id"], exc)
    except (AabError, ProviderError) as exc:
        code = getattr(exc, "code", "unknown")
        retryable = getattr(exc, "retryable", False)
        with engine.begin() as conn:
            state = fail_job(conn, job["id"], code=code, message=str(exc),
                             retryable=retryable,
                             detail=getattr(exc, "detail", None))
        log.warning("fail   %s %s [%s] -> %s: %s", job["kind"], job["id"], code, state, exc)
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("crash  %s %s", job["kind"], job["id"])
        with engine.begin() as conn:
            fail_job(conn, job["id"], code="internal_error",
                     message=f"{type(exc).__name__}: {exc}", retryable=True)
    else:
        with engine.begin() as conn:
            finish_job(conn, job["id"])
        log.info("done   %s %s in %.1fs", job["kind"], job["id"],
                 time.monotonic() - started)
    finally:
        heartbeat_stop.set()
    return True


def drain(engine: sa.Engine, worker_id: str, handlers: dict[str, Handler],
          settings: Settings) -> int:
    """Run until the queue is empty. Used by tests and the ``--once`` CLI mode."""
    global _PAUSED
    count = 0
    while True:
        _PAUSED = False
        if not run_once(engine, worker_id, handlers, settings):
            break
        count += 1
        if _PAUSED:
            # The kill switch is engaged; leave the rest of the queue for later.
            break
        if count > 10_000:
            raise RuntimeError("drain loop did not terminate")
    return count


def job_status(engine: sa.Engine, job_id: str) -> dict:
    with engine.connect() as conn:
        job = get_job(conn, job_id)
    return {
        "id": job["id"],
        "kind": job["kind"],
        "state": job["state"],
        "progress": job["progress"],
        "total": job["total"],
        "error": job["error"],
        "updated_at": job["updated_at"].isoformat() + "Z",
        "age_s": int((utcnow() - job["created_at"]).total_seconds()),
    }
