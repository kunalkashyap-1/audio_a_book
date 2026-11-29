from __future__ import annotations

from pydantic import BaseModel, Field


class BookSummary(BaseModel):
    id: str
    title: str
    author: str | None
    language: str
    status: str
    chapters: int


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


class UploadResult(BaseModel):
    book_id: str
    revision_id: str
    job_id: str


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
