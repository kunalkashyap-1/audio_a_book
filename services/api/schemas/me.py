"""Account-scoped settings and books: everything behind ``/api/v1/me``."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MyBook(BaseModel):
    """One of the caller's own works, including ones they have deleted."""

    id: str
    title: str
    author: str | None
    language: str
    status: str
    chapters: int
    rights_basis: str
    series_id: str | None = None
    series_title: str | None = None
    series_position: int | None = None
    created_at: datetime
    deleted_at: datetime | None = None
    # Voice summary: who is cast, the engine they were voiced for, and whether that
    # still matches the speech engine active now.
    voices: list[str] = Field(default_factory=list)
    voice_model_family: str | None = None
    active_model_family: str | None = None
    engine_mismatch: bool = False
    narration_mode: str | None = None
    narration_character: str | None = None
    narration_warning: bool = False
    user_narration_overrides: int = 0


class MyBookPage(BaseModel):
    items: list[MyBook]
    total: int


class UserNarrationSet(BaseModel):
    # None clears the account's choice and falls back to the global decision.
    character_id: str | None = None


class UserNarrationInfo(BaseModel):
    book_id: str
    chapter_ordinal: int
    character_id: str | None = None
    # "user" (this account), "global" (operator override) or None (automatic).
    source: str | None = None


class UserLLMConfigInfo(BaseModel):
    """The caller's own narration provider. The key is never returned."""

    kind: str
    base_url: str
    model: str
    has_key: bool = False
    key_hint: str | None = None
    timeout_s: float
    max_tokens: int
    context_window: int | None = None
    enabled: bool = True
    updated_at: datetime | None = None


class QuotaStatus(BaseModel):
    """Shared-model allowance for this account. ``applies`` is false when unlimited."""

    applies: bool
    own_provider: bool = False
    book_limit: int
    books_used: int
    book_resets_at: datetime | None = None
    chapter_limit: int
    chapters_used: int
    chapter_resets_at: datetime | None = None


class UserLLMStatus(BaseModel):
    # Whether the administrator lets accounts use the shared model when they have no
    # provider of their own.
    shared_access: bool
    # Display name only: never expose the shared base URL or key to a normal account.
    shared_model: str | None = None
    configured: bool = False
    config: UserLLMConfigInfo | None = None
    # True when this account can currently prepare books with AI (own provider, or the
    # shared route while sharing is enabled).
    can_prepare: bool = False
    quota: QuotaStatus


class UserLLMConfigSet(BaseModel):
    kind: Literal["ollama", "openai_compatible"] = "openai_compatible"
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    # Omit or send null to keep the stored key; send "" to remove it.
    api_key: str | None = Field(default=None, max_length=1000)
    timeout_s: float = Field(default=90.0, ge=1, le=3600)
    max_tokens: int = Field(default=1200, ge=64, le=32768)
    context_window: int | None = Field(default=None, ge=512, le=4_000_000)


class UserLLMProbe(BaseModel):
    ok: bool
    error: str | None = None
    latency_ms: int | None = None
