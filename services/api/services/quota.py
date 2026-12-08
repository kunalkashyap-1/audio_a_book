"""Shared-model quotas for accounts without a narration provider of their own.

An account that uses the administrator's shared model gets one book per week and two
chapters per day by default (both rolling windows, both configurable globally). Usage is
derived from the jobs the account requested, so a terminal failure returns the slot and
there is no counter to drift. Accounts with their own provider, administrators and the
operator token are exempt.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import aab_db as db
from aab_core import TooManyRequests, utcnow


def as_utc(value: datetime | None) -> datetime | None:
    """Tag a stored naive UTC timestamp so JSON clients parse it unambiguously."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _own_provider(conn, user_id: str) -> bool:
    config = db.get_user_llm_config(conn, user_id)
    return bool(config and config.get("enabled", True))


def applies(conn, user_id: str | None, *, admin: bool = False) -> bool:
    """Whether the shared-model quota governs this caller right now."""
    if not user_id or admin:
        return False
    if not db.llm_shared_access(conn):
        return False
    return not _own_provider(conn, user_id)


def _iso(value: datetime | None) -> str | None:
    # Stored timestamps are naive UTC; clients need an unambiguous instant.
    return value.isoformat() + "Z" if value else None


def _duration(delta: timedelta) -> str:
    seconds = max(60, int(delta.total_seconds()))
    if seconds >= 86_400:
        count = max(1, round(seconds / 86_400))
        return f"{count} day{'s' if count != 1 else ''}"
    if seconds >= 3_600:
        count = max(1, round(seconds / 3_600))
        return f"{count} hour{'s' if count != 1 else ''}"
    count = max(1, round(seconds / 60))
    return f"{count} minute{'s' if count != 1 else ''}"


def _remaining(resets_at: datetime | None) -> str:
    return _duration(resets_at - utcnow()) if resets_at else "a little while"


def _book_error(resets_at: datetime | None) -> TooManyRequests:
    return TooManyRequests(
        "You've reached this week's book limit for the shared model. "
        f"It resets in {_remaining(resets_at)}. Add your own provider in "
        "Settings → Narration AI to remove the limit.",
        kind="book", resets_at=_iso(resets_at))


def _chapter_error(resets_at: datetime | None) -> TooManyRequests:
    return TooManyRequests(
        "You've reached today's chapter limit for the shared model. "
        f"The next chapter can be prepared in {_remaining(resets_at)}. Add your own "
        "provider in Settings → Narration AI to remove the limit.",
        kind="chapter", resets_at=_iso(resets_at))


def status(conn, user_id: str, *, admin: bool = False) -> dict:
    """Limits, usage and the next reset for the account settings screen."""
    limits = db.shared_model_limits(conn)
    books = db.book_quota_usage(conn, user_id)
    chapters = db.chapter_quota_usage(conn, user_id)
    return {
        "applies": applies(conn, user_id, admin=admin),
        "own_provider": _own_provider(conn, user_id),
        "book_limit": limits["books_per_week"],
        "books_used": books["used"],
        "book_resets_at": as_utc(books["resets_at"]),
        "chapter_limit": limits["chapters_per_day"],
        "chapters_used": chapters["used"],
        "chapter_resets_at": as_utc(chapters["resets_at"]),
    }


def require_book_slot(conn, user_id: str, work_id: str | None = None, *,
                      admin: bool = False, pending: int = 0) -> None:
    """Raise 429 when a new book would exceed the weekly shared-model allowance.

    ``work_id`` is omitted for an upload (always a new work); when given, preparing a
    work that already counts this week costs nothing extra. ``pending`` reserves slots
    for imports that are in flight but have no ingest job yet.
    """
    if not applies(conn, user_id, admin=admin):
        return
    usage = db.book_quota_usage(conn, user_id)
    if work_id and work_id in usage["entities"]:
        return
    limit = db.shared_model_limits(conn)["books_per_week"]
    if usage["used"] + pending >= limit:
        raise _book_error(usage["resets_at"])


def chapter_allowance(conn, user_id: str, *, admin: bool = False) -> dict | None:
    """``None`` when unlimited, else the remaining new-chapter slots and what already counts."""
    if not applies(conn, user_id, admin=admin):
        return None
    usage = db.chapter_quota_usage(conn, user_id)
    limit = db.shared_model_limits(conn)["chapters_per_day"]
    return {
        "remaining": max(0, limit - usage["used"]),
        "counted": set(usage["entities"]),
        "resets_at": usage["resets_at"],
    }


def require_chapter_slot(conn, user_id: str, chapter_id: str, *,
                         admin: bool = False) -> None:
    """Raise 429 when rendering a chapter that is not already counted today."""
    allowance = chapter_allowance(conn, user_id, admin=admin)
    if allowance is None or chapter_id in allowance["counted"]:
        return
    if allowance["remaining"] <= 0:
        raise _chapter_error(allowance["resets_at"])
