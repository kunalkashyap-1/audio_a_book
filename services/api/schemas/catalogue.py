"""Pydantic IO models for the public catalogue search endpoint."""

from __future__ import annotations

from pydantic import BaseModel


class CatalogueResult(BaseModel):
    source: str
    identifier: str
    title: str
    author: str | None
    language: str
    rights_basis: str


class CatalogueSearchPage(BaseModel):
    results: list[CatalogueResult]
