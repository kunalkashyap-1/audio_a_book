from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import Engine

from aab_core import NotFound
from services.api.dependencies import (Caller, can_view, get_caller, get_engine,
                                       get_provider, get_settings, require_writer)
from services.api.schemas.audio import (ChapterManifest, RenderOptions, RenderPending,
                                        RenderRequest)
from services.api.schemas.chapters import ChapterSegments, ChapterSummary
from services.api.services import audio as audio_service
from services.api.services import chapters as chapters_service

router = APIRouter(tags=["audio"])


@router.post("/chapters/{chapter_id}/audio", status_code=202,
             response_model=RenderRequest)
def request_audio(
    chapter_id: str,
    payload: RenderOptions | None = None,
    caller: Caller = Depends(require_writer),
    engine: Engine = Depends(get_engine),
    provider=Depends(get_provider),
) -> dict:
    actor = caller.user_id or ("admin" if caller.admin else "user")
    return audio_service.request_render(
        engine, provider, chapter_id,
        force=bool(payload and payload.force),
        rebuild=bool(payload and payload.rebuild),
        reason=payload.reason if payload else None,
        actor=actor,
        requested_by=caller.user_id,
        admin=caller.admin,
    )


@router.get("/chapters/{chapter_id}/audio", response_model=None,
            responses={200: {"model": ChapterManifest}, 202: {"model": RenderPending}})
def get_audio(
    chapter_id: str,
    request: Request,
    lite: bool = False,
    settings=Depends(get_settings),
    engine: Engine = Depends(get_engine),
) -> Response:
    caller = get_caller(request)
    work = audio_service.chapter_work(engine, chapter_id)
    if not can_view(work, caller):
        raise NotFound("chapter not found")
    status, payload = audio_service.render_status(
        settings, engine, chapter_id, admin=caller.admin, lite=lite)
    headers = {"Cache-Control": "no-store"}
    if status == 200:
        # The manifest is regenerated only when the chapter is re-rendered, so an ETag
        # turns a replay into a tiny 304 instead of another full manifest over the wire.
        etag = (f'"{payload.get("render_set_id")}-{payload.get("render_generation")}'
                f'-{"lite" if lite else "full"}"')
        headers = {"Cache-Control": "private, no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
    return JSONResponse(status_code=status, content=payload, headers=headers)


@router.get("/chapters/{chapter_id}/summary", response_model=ChapterSummary)
def chapter_summary(chapter_id: str,
                    engine: Engine = Depends(get_engine)) -> dict:
    return chapters_service.chapter_summary(engine, chapter_id)


@router.get("/chapters/{chapter_id}/segments", response_model=ChapterSegments)
def chapter_segments(chapter_id: str,
                     engine: Engine = Depends(get_engine)) -> dict:
    return chapters_service.chapter_segments(engine, chapter_id)
