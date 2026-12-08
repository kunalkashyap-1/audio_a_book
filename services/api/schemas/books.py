from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class BookSummary(BaseModel):
    id: str
    title: str
    author: str | None
    language: str
    status: str
    chapters: int
    rights_basis: str
    word_count: int = 0
    description: str | None = None
    cover_url: str | None = None
    series_id: str | None = None
    series_title: str | None = None
    series_position: int | None = None
    created_at: datetime
    # True when this work is the caller's own upload or import.
    mine: bool = False


class BookPage(BaseModel):
    """Paginated catalogue. Anonymous callers see shareable works only."""

    items: list[BookSummary]
    total: int
    limit: int
    offset: int


class WorkInfo(BaseModel):
    id: str
    title: str
    author: str | None
    language: str
    status: str
    rights_basis: str
    description: str | None = None
    cover_url: str | None = None
    series_id: str | None = None
    series_title: str | None = None
    series_position: int | None = None
    created_at: datetime | None = None


class ChapterState(BaseModel):
    id: str
    ordinal: int
    title: str
    word_count: int
    pov_label: str | None = None
    status: str
    progress: int
    total: int
    rendering: bool = False
    audio_stale: bool = False
    # Who reads the non-dialogue prose: the resolved POV in a first-person chapter, the
    # base narrator in a third-person one. ``state`` may be ``bound``, ``manual``,
    # ``third_person``, ``mixed``, ``unresolved`` or a ``shadow:`` preview.
    narration_mode: str | None = None
    narration_state: str | None = None
    narration_character: str | None = None
    narration_confidence: float | None = None
    narration_override_character_id: str | None = None
    narration_override_character: str | None = None
    # "user" when this account's own choice wins, "global" for the operator default.
    narration_override_source: str | None = None


class CastMember(BaseModel):
    character_id: str | None
    name: str
    voice: str | None
    profile_id: str
    role: str | None = None
    persona: dict = Field(default_factory=dict)
    verified_by: str | None = None


class BookDetail(BaseModel):
    work: WorkInfo
    chapters: list[ChapterState]
    cast: list[CastMember]
    revision_status: str | None = None
    error: str | None = None
    # True when any voice came from the deterministic fallback rather than a verified
    # LLM decision. The web UI uses this to tell the operator to re-upload.
    needs_attention: bool = False
    # The speech engine the cast was voiced for vs the one active now. A mismatch means
    # the audio must be prepared again with the current engine.
    voice_model_family: str | None = None
    active_model_family: str | None = None
    engine_mismatch: bool = False
    # True when the caller owns this work; the per-account narration picker needs it.
    owned_by_me: bool = False


class UploadResult(BaseModel):
    book_id: str
    revision_id: str
    job_id: str


class BookMetadataPreview(BaseModel):
    """What the upload form shows before the user confirms an upload."""

    title: str | None = None
    author: str | None = None
    description: str | None = None
    language: str | None = None
    cover_data_url: str | None = None


class UploadPresign(BaseModel):
    """Presigned upload target: the client PUTs file bytes to ``upload_url?token=``."""

    book_id: str
    revision_id: str
    upload_id: str
    upload_url: str
    upload_token: str
    expires_at: str


class M4bExportRequest(BaseModel):
    job_id: str
    created: bool
    status: str


class M4bExportStatus(BaseModel):
    exported: bool
    master_url: str | None
