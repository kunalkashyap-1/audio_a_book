"""Catalogue search: unified public search across enabled connectors."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Engine

from services.api.dependencies import get_engine
from services.api.schemas.catalogue import CatalogueSearchPage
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
