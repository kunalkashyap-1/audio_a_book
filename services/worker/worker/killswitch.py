"""The operator kill switch — one database row, three modes, a 5-second gate.

``normal`` runs everything; ``cache_only`` and ``hard_stop`` stop every new TTS/LLM
provider call while cached audio keeps playing. Workers poll the row each loop, and every
guarded provider call re-reads it (with a 1.5 s cache), so a flip is observed well inside
the 5-second gate even mid-job. A paused job is requeued, never failed.
"""

from __future__ import annotations

import threading
import time

import sqlalchemy as sa

import aab_db as db
from aab_core import Paused

# A short cache keeps provider calls cheap while still observing a flip in under 5 s.
_TTL = 1.5
_lock = threading.Lock()
_state: dict[int, tuple[float, str]] = {}


def mode(engine: sa.Engine, *, refresh: bool = False) -> str:
    """Current mode for this engine (``normal``, ``cache_only`` or ``hard_stop``)."""
    key = id(engine)
    now = time.monotonic()
    if not refresh:
        with _lock:
            hit = _state.get(key)
            if hit and now - hit[0] < _TTL:
                return hit[1]
    with engine.connect() as conn:
        current = db.get_kill_switch(conn)
    with _lock:
        _state[key] = (now, current)
    return current


def is_paused(engine: sa.Engine, *, refresh: bool = False) -> bool:
    return mode(engine, refresh=refresh) != "normal"


def ensure_allowed(engine: sa.Engine) -> None:
    """Raise :class:`aab_core.Paused` when provider calls are currently forbidden."""
    current = mode(engine)
    if current != "normal":
        raise Paused(f"provider calls paused ({current})")


def guard(engine: sa.Engine):
    """A zero-argument callable suitable for ``ChatClient(guard=...)``."""
    return lambda: ensure_allowed(engine)


def reset() -> None:
    """Forget cached modes (tests that flip the switch in the same process)."""
    with _lock:
        _state.clear()
