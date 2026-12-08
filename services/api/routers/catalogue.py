"""Catalogue search and import: public sources anyone can browse, accounts can import."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import Engine

from aab_core import Settings
from services.api.dependencies import (Caller, get_engine, get_settings,
                                       require_writer)
from services.api.schemas.catalogue import (CatalogueHighlights,
                                            CatalogueImportRequest,
                                            CatalogueImportResult,
                                            CatalogueSearchPage)
from services.api.services import catalogue as catalogue_service

router = APIRouter(tags=["catalogue"])


@router.get("/catalogue/search", response_model=CatalogueSearchPage)
def search(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    engine: Engine = Depends(get_engine),
) -> dict:
    results = catalogue_service.search(engine, q, limit=limit)
    return {"results": results}


@router.get("/catalogue/highlights", response_model=CatalogueHighlights)
def highlights(limit: int = Query(12, ge=1, le=50)) -> dict:
    """Hot, trending and latest public books for the home page."""
    return catalogue_service.highlights(limit)


@router.get("/catalogue/cover", response_class=FileResponse)
def cover(url: str, settings: Settings = Depends(get_settings)) -> FileResponse:
    """Same-origin, cached cover for an allowlisted public catalogue image."""
    target = catalogue_service.local_cover(settings, url)
    return FileResponse(
        target, media_type=catalogue_service.cover_mime(target),
        headers={"Cache-Control": "public, max-age=86400"})


@router.post("/catalogue/import", response_model=CatalogueImportResult,
             status_code=202)
def import_public(payload: CatalogueImportRequest,
                  caller: Caller = Depends(require_writer),
                  engine: Engine = Depends(get_engine),
                  settings: Settings = Depends(get_settings)) -> dict:
    """Import a public-domain edition from an internet catalogue source."""
    return catalogue_service.import_public(
        engine, caller, adapter_id=payload.adapter_id,
        identifier=payload.identifier, title=payload.title,
        author=payload.author, language=payload.language, settings=settings)
