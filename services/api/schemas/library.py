from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from services.api.schemas.books import BookSummary


class ProgressUpdate(BaseModel):
    position_ms: int = 0
    duration_ms: int | None = None


class ProgressState(BaseModel):
    chapter_id: str
    position_ms: int
    duration_ms: int | None
    updated_at: datetime | None


class BookProgress(BaseModel):
    work_id: str
    chapters: list[ProgressState]
    last: ProgressState | None


class BookmarkCreate(BaseModel):
    position_ms: int = 0
    label: str | None = None


class BookmarkOut(BaseModel):
    id: str
    chapter_id: str
    work_id: str
    position_ms: int
    label: str | None
    created_at: datetime | None
    updated_at: datetime | None


class BookmarkList(BaseModel):
    items: list[BookmarkOut]
    total: int


class LibraryEntry(BaseModel):
    work_id: str
    added_at: datetime


class LibraryItem(BaseModel):
    """A work on the user's shelf, with the time it was added."""

    id: str
    title: str
    author: str | None
    language: str
    status: str
    rights_basis: str
    description: str | None = None
    cover_url: str | None = None
    word_count: int = 0
    chapters: int = 0
    series_id: str | None = None
    series_title: str | None = None
    series_position: int | None = None
    added_at: datetime


class LibraryPage(BaseModel):
    items: list[LibraryItem]
    total: int


class HiddenBookPage(BaseModel):
    """Books the caller removed from their own view; still present for everyone else."""

    items: list[BookSummary]
    total: int