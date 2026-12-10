from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class RenderOptions(BaseModel):
    """Optional body for ``POST /chapters/{id}/audio``.

    ``force`` re-renders only when the chapter's voice assignments changed since the
    current master was produced. An unchanged chapter returns its ready audio.
    """

    force: bool = False
    # Start a new generation even when text and voices are unchanged (replace a bad
    # master). ``force`` alone still only re-renders when the voice hash changed.
    rebuild: bool = False
    reason: str | None = Field(default=None, max_length=500)


class RenderRequest(BaseModel):
    """Response to ``POST /chapters/{id}/audio``: 202 body, or the live render state."""

    job_id: str | None
    status: str
    progress: int | None = None
    total: int | None = None
    render_generation: int | None = None
    forced: bool = False


class RenderPending(BaseModel):
    """Response to ``GET /chapters/{id}/audio`` while there is no manifest yet."""

    status: str
    progress: int = 0
    total: int = 0
    job_id: str | None = None
    # The job state lets a client stop polling on a terminal failure instead of waiting
    # for its own timeout. ``job_error`` carries the worker's message when there is one.
    job_state: str | None = None
    job_error: str | None = None
    render_generation: int | None = None


class GenerateResult(BaseModel):
    """Response to ``POST /books/{id}/generate``: how many chapters were targeted."""

    chapters: int
    jobs_created: int
    # Chapters left for after the shared-model allowance resets (0 when unlimited).
    deferred: int = 0
    chapter_resets_at: datetime | None = None


class ManifestSegment(BaseModel):
    """One synthesised segment as stored in the chapter's manifest.json."""

    ordinal: int
    segment_id: str
    render_key: str
    kind: str
    speaker: str
    text: str
    duration_ms: int


class ChapterManifest(BaseModel):
    """The 200 response to ``GET /chapters/{id}/audio`` — the player's data source."""

    chapter_id: str
    chapter_title: str | None
    chapter_ordinal: int
    work_id: str
    render_set_id: str
    render_generation: int | None = None
    voice_hash: str | None = None
    policy_version: str
    model_family: str
    duration_ms: int
    complete: bool
    segment_count: int
    rendered_count: int
    master_url: str | None
    segments: list[ManifestSegment]
