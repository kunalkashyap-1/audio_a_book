"""Pydantic IO models for the live activity feed."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class LiveEvent(BaseModel):
    """One job change: enough for a client to refresh the affected views."""

    id: str
    kind: str
    state: str
    progress: int = 0
    total: int = 0
    target_type: str
    target_id: str
    updated_at: datetime
    # Friendly explanation on failure; raw worker detail only for operators.
    error: str | None = None


class LiveEventBatch(BaseModel):
    events: list[LiveEvent]
    # Pass back as ``since`` to receive only what changed afterwards.
    cursor: datetime
