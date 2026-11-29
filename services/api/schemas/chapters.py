from __future__ import annotations

from pydantic import BaseModel


class ChapterSummary(BaseModel):
    chapter_id: str
    summary: str | None


class SegmentInfo(BaseModel):
    segment_id: str
    kind: str
    text: str
    speaker_kind: str
    character_id: str | None
    text_hash: str
    attribution_state: str | None


class ChapterSegments(BaseModel):
    segments: list[SegmentInfo]
