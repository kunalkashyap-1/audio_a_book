"""Account-scoped routes: own books and own narration provider.

Mounted at ``/api/v1/me`` and gated by ``require_user``: these endpoints never expose
another account's data. The operator token alone is not enough — an account is required.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import Engine

from services.api.dependencies import (Caller, get_engine, get_provider,
                                       get_settings, require_user)
from services.api.schemas.me import (MyBookPage, UserLLMConfigSet, UserLLMProbe,
                                     UserLLMStatus, UserNarrationInfo,
                                     UserNarrationSet)
from services.api.services import me as me_service

router = APIRouter(tags=["me"])


@router.get("/books", response_model=MyBookPage)
def list_my_books(caller: Caller = Depends(require_user),
                  engine: Engine = Depends(get_engine),
                  provider=Depends(get_provider)) -> dict:
    return me_service.my_books(
        engine, caller.user_id, active_model=getattr(provider, "model_id", None))


@router.put("/books/{book_id}/chapters/{chapter_ordinal}/narration",
            response_model=UserNarrationInfo)
def set_my_narration(payload: UserNarrationSet, book_id: str, chapter_ordinal: int,
                     caller: Caller = Depends(require_user),
                     engine: Engine = Depends(get_engine)) -> dict:
    """Set this account's narration voice for a chapter of one of its books."""
    return me_service.set_narration_voice(
        engine, caller.user_id, book_id, chapter_ordinal, payload.character_id)


@router.delete("/books/{book_id}/chapters/{chapter_ordinal}/narration",
               response_model=UserNarrationInfo)
def clear_my_narration(book_id: str, chapter_ordinal: int,
                       caller: Caller = Depends(require_user),
                       engine: Engine = Depends(get_engine)) -> dict:
    """Drop the account's choice; the global or automatic narration applies again."""
    return me_service.set_narration_voice(
        engine, caller.user_id, book_id, chapter_ordinal, None)


# ---------------------------------------------------------------- narration provider

@router.get("/llm/config", response_model=UserLLMStatus)
def get_llm_config(caller: Caller = Depends(require_user),
                   engine: Engine = Depends(get_engine),
                   settings=Depends(get_settings)) -> dict:
    return me_service.llm_status(engine, settings, caller.user_id,
                                 admin=caller.admin)


@router.put("/llm/config", response_model=UserLLMStatus)
def save_llm_config(payload: UserLLMConfigSet,
                    caller: Caller = Depends(require_user),
                    engine: Engine = Depends(get_engine),
                    settings=Depends(get_settings)) -> dict:
    return me_service.save_llm_config(
        engine, settings, caller.user_id,
        kind=payload.kind, base_url=payload.base_url, model=payload.model,
        api_key=payload.api_key, timeout_s=payload.timeout_s,
        max_tokens=payload.max_tokens, context_window=payload.context_window,
        admin=caller.admin)


@router.delete("/llm/config", response_model=UserLLMStatus)
def delete_llm_config(caller: Caller = Depends(require_user),
                      engine: Engine = Depends(get_engine),
                      settings=Depends(get_settings)) -> dict:
    return me_service.delete_llm_config(engine, settings, caller.user_id,
                                        admin=caller.admin)


@router.post("/llm/probe", response_model=UserLLMProbe)
def probe_llm_config(caller: Caller = Depends(require_user),
                     engine: Engine = Depends(get_engine),
                     settings=Depends(get_settings)) -> dict:
    return me_service.probe_user_config(engine, settings, caller.user_id)
