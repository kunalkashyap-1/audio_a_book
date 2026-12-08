"""Pydantic IO models for the public catalogue search and import endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CatalogueResult(BaseModel):
    source: str
    # Friendly provider name ("Project Gutenberg (Gutendex)", "Standard Ebooks").
    source_name: str
    identifier: str
    title: str
    author: str | None
    language: str
    rights_basis: str
    # Remote cover image and a short teaser for cards, when the source provides them.
    cover_url: str | None = None
    description: str | None = None


class CatalogueSearchPage(BaseModel):
    results: list[CatalogueResult]


class CatalogueImportRequest(BaseModel):
    adapter_id: str = Field(min_length=1, max_length=80)
    identifier: str = Field(min_length=1, max_length=200)
    # Card metadata the user just saw. The downloaded edition is often poorly
    # labelled (bare archive.org scans), so the worker uses these as a fallback.
    title: str | None = Field(default=None, max_length=500)
    author: str | None = Field(default=None, max_length=300)
    language: str | None = Field(default=None, max_length=35)


class CatalogueImportResult(BaseModel):
    job_id: str | None
    created: bool
    # A re-import of an item this account previously deleted restores the existing
    # work instead of queueing a duplicate; job_id may then be the original job.
    restored: bool = False
    work_id: str | None = None


class CatalogueHighlights(BaseModel):
    """Discovery rails for the home page; a rail is empty when its source is unreachable."""

    hot: list[CatalogueResult]
    trending: list[CatalogueResult]
    latest: list[CatalogueResult]
