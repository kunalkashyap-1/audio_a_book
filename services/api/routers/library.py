"""Library and playback-progress routes. Signed-in users only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from aab_core import NotFound
from services.api.dependencies import can_view, get_engine, require_user
from services.api.schemas.library import (BookProgress, BookmarkCreate, BookmarkList,
                                          BookmarkOut, HiddenBookPage, LibraryEntry,
                                          LibraryPage, ProgressState, ProgressUpdate)
from services.api.services import books as books_service
from services.api.services import library as library_service

router = APIRouter(tags=["library"])


def _require_visible(engine, work_id: str, caller) -> None:
    work = books_service.get_work(engine, work_id)
    if not can_view(work, caller):
        raise NotFound("book not found")


@router.get("", response_model=LibraryPage, include_in_schema=False)
@router.get("/", response_model=LibraryPage)
def list_library(request: Request, caller=Depends(require_user),
                 engine=Depends(get_engine)) -> dict:
    rows = library_service.list_library(engine, caller.user_id)
    return {"items": rows, "total": len(rows)}


@router.post("/works/{work_id}", status_code=201, response_model=LibraryEntry)
def add_to_library(request: Request, work_id: str,
                   caller=Depends(require_user),
                   engine=Depends(get_engine)):
    entry = library_service.add_to_library(engine, caller.user_id, work_id)
    return LibraryEntry(work_id=work_id, added_at=entry["created_at"])


@router.delete("/works/{work_id}", status_code=204)
def remove_from_library(request: Request, work_id: str,
                        caller=Depends(require_user),
                        engine=Depends(get_engine)):
    library_service.remove_from_library(engine, caller.user_id, work_id)
    return None


@router.post("/works/{work_id}/hide", status_code=204)
def hide_book(request: Request, work_id: str,
              caller=Depends(require_user),
              engine=Depends(get_engine)):
    """Remove a book from this user's home and shelf without deleting the work."""
    _require_visible(engine, work_id, caller)
    library_service.hide_book(engine, caller.user_id, work_id)
    return None


@router.delete("/works/{work_id}/hide", status_code=204)
def unhide_book(request: Request, work_id: str,
                caller=Depends(require_user),
                engine=Depends(get_engine)):
    _require_visible(engine, work_id, caller)
    library_service.unhide_book(engine, caller.user_id, work_id)
    return None


@router.get("/hidden", response_model=HiddenBookPage)
def list_hidden(request: Request, caller=Depends(require_user),
                engine=Depends(get_engine)) -> dict:
    rows = library_service.list_hidden(engine, caller.user_id)
    return {"items": rows, "total": len(rows)}


@router.put("/progress/{chapter_id}", response_model=ProgressState)
def set_progress(request: Request, chapter_id: str, payload: ProgressUpdate,
                 caller=Depends(require_user),
                 engine=Depends(get_engine)):
    return library_service.set_progress(engine, caller.user_id, chapter_id,
                                        position_ms=payload.position_ms,
                                        duration_ms=payload.duration_ms)


@router.get("/progress/{chapter_id}", response_model=ProgressState | None)
def get_progress(request: Request, chapter_id: str,
                 caller=Depends(require_user),
                 engine=Depends(get_engine)):
    return library_service.get_progress(engine, caller.user_id, chapter_id)


@router.get("/works/{work_id}/progress", response_model=BookProgress)
def book_progress(request: Request, work_id: str,
                  caller=Depends(require_user),
                  engine=Depends(get_engine)):
    return library_service.book_progress(engine, caller.user_id, work_id)


@router.post("/bookmarks/{chapter_id}", response_model=BookmarkOut)
def set_bookmark(request: Request, chapter_id: str, payload: BookmarkCreate,
                 caller=Depends(require_user),
                 engine=Depends(get_engine)):
    return library_service.set_bookmark(engine, caller.user_id, chapter_id,
                                        position_ms=payload.position_ms,
                                        label=payload.label)


@router.get("/bookmarks", response_model=BookmarkList)
def list_bookmarks(request: Request, caller=Depends(require_user),
                   engine=Depends(get_engine)):
    items = library_service.list_bookmarks(engine, caller.user_id)
    return {"items": items, "total": len(items)}


@router.delete("/bookmarks/{chapter_id}", status_code=204)
def delete_bookmark(request: Request, chapter_id: str,
                    caller=Depends(require_user),
                    engine=Depends(get_engine)):
    library_service.delete_bookmark(engine, caller.user_id, chapter_id)
    return None
