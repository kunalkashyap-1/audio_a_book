"""Admin management plane — canonical v1 only, operator/admin token required.

This router never writes SQL itself: it authorises, parses input and delegates to
``services.api.services.admin``. Every mutation there records an audit row atomically.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Engine

from services.api.dependencies import (Caller, get_engine, get_provider,
                                       get_settings, require_admin)
from services.api.schemas.admin import (AdminAction, AdminAuditPage, AdminBudget,
                                         AdminBudgetPage, AdminBudgetSet,
                                         AdminCataloguePage, AdminCharactersPage,
                                        AdminDialogueCorrectionPage, AdminDuplicatePage,
                                        AdminJob, AdminJobDetail, AdminJobPage,
                                        AdminWorkDeletion,
                                        AdminJobId, AdminOverview, AdminSeries,
                                        AdminSeriesDetail, AdminSeriesMerge,
                                        AdminSeriesPage, AdminWork,
                                        AdminWorkPage, AdminWorkSeriesSet,
                                        ChapterRetitle,
                                        ChapterRetitleResult, CatalogueImportPayload,
                                        ChapterNarrationResult, ChapterNarrationSet,
                                        ConnectorEnabledPayload, ConnectorStatus,
                                        CreateCharacterPayload, DialogueCorrectionPayload,
                                        FeatureFlag, FlagValue, JobAction,
                                        KillSwitch, KillSwitchSet,
                                        LLMConfigPage, LLMModelsPage, LLMProbeResult,
                                        LLMProviderCreate, LLMProviderInfo,
                                        LLMProviderUpdate, LLMRouteInfo, LLMRouteSet,
                                        LLMSharedAccessInfo, LLMSharedAccessSet,
                                        ProviderInfo, SharedModelQuotaInfo,
                                        SharedModelQuotaPage, SharedModelQuotaSet,
                                        SystemStatus,
                                        WorkDeletePayload, WorkUpdate,
                                        TTSConfigPage, TTSProviderCreate, TTSProviderInfo,
                                        TTSProviderUpdate, TTSRouteInfo, TTSRouteSet,
                                        VoiceRecastPayload, VoiceRecastResult)
from services.api.services import admin as admin_service

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])


# ---------------------------------------------------------------- overview

@router.get("/overview", response_model=AdminOverview)
def overview(
    engine: Engine = Depends(get_engine),
    settings=Depends(get_settings),
    provider=Depends(get_provider),
) -> dict:
    return admin_service.overview(engine, settings, provider)


@router.get("/system", response_model=SystemStatus)
def system_status(
    engine: Engine = Depends(get_engine),
    settings=Depends(get_settings),
) -> dict:
    """Host resources, storage budget, services and worker/model state."""
    return admin_service.system_status(engine, settings)


# ---------------------------------------------------------------- jobs

@router.get("/jobs", response_model=AdminJobPage)
def list_jobs(
    state: str | None = None,
    kind: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.list_jobs(
        engine, state=state, kind=kind, limit=limit, offset=offset)


@router.get("/jobs/{job_id}", response_model=AdminJobDetail)
def job_detail(job_id: str, engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.job_detail(engine, job_id)


@router.post("/jobs/{job_id}/retry", response_model=AdminJob)
def retry_job(
    job_id: str,
    payload: JobAction | None = None,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.retry_job(
        engine, job_id, caller, reason=payload.reason if payload else None)


@router.post("/jobs/{job_id}/cancel", response_model=AdminJob)
def cancel_job(
    job_id: str,
    payload: JobAction | None = None,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.cancel_job(
        engine, job_id, caller, reason=payload.reason if payload else None)


@router.post("/jobs/{job_id}/pause", response_model=AdminJob)
def pause_job(
    job_id: str,
    payload: JobAction | None = None,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    """Pause a chapter TTS job; the worker stops between batches and keeps its cache."""
    return admin_service.pause_job(
        engine, job_id, caller, reason=payload.reason if payload else None)


@router.post("/jobs/{job_id}/resume", response_model=AdminJob)
def resume_job(
    job_id: str,
    payload: JobAction | None = None,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    """Requeue a paused chapter TTS job."""
    return admin_service.resume_job(
        engine, job_id, caller, reason=payload.reason if payload else None)


# ---------------------------------------------------------------- works

@router.get("/works", response_model=AdminWorkPage)
def list_works(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.list_works(engine)


@router.patch("/works/{work_id}", response_model=AdminWork)
def update_work(
    work_id: str,
    payload: WorkUpdate,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.update_work(
        engine, work_id, caller,
        shareable=payload.shareable, status=payload.status, reason=payload.reason)


# ---------------------------------------------------------------- series

@router.get("/series", response_model=AdminSeriesPage)
def list_series(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.list_series(engine)


@router.get("/series/{series_id}", response_model=AdminSeriesDetail)
def get_series(series_id: str, engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.series(engine, series_id)


@router.put("/works/{work_id}/series", response_model=AdminWork)
def set_work_series(
    work_id: str,
    payload: AdminWorkSeriesSet,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
    provider=Depends(get_provider),
    settings=Depends(get_settings),
) -> dict:
    return admin_service.link_work_to_series(
        engine, work_id, caller, title=payload.title, author=payload.author,
        position=payload.position, reason=payload.reason,
        provider=provider, settings=settings)


@router.post("/series/{series_id}/characters/{source_id}/merge",
             response_model=AdminSeriesDetail)
def merge_series_characters(
    series_id: str,
    source_id: str,
    payload: AdminSeriesMerge,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.merge_series_characters(
        engine, series_id, source_id, payload.into, caller, payload.reason)


# ---------------------------------------------------------------- flags

@router.get("/flags", response_model=list[FeatureFlag])
def list_flags(engine: Engine = Depends(get_engine)) -> list[dict]:
    return admin_service.list_flags(engine)


@router.put("/flags/{key}", response_model=FeatureFlag)
def set_flag(
    key: str,
    payload: FlagValue,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.set_flag(
        engine, key, payload.value, caller, reason=payload.reason)


@router.delete("/flags/{key}", status_code=204)
def delete_flag(
    key: str,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
    reason: str | None = None,
) -> None:
    admin_service.delete_flag(engine, key, caller, reason=reason)
    return None


# ---------------------------------------------------------------- kill switch

@router.get("/kill-switch", response_model=KillSwitch)
def get_kill_switch(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.kill_switch(engine)


@router.put("/kill-switch", response_model=KillSwitch)
def set_kill_switch(
    payload: KillSwitchSet,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.set_kill_switch(
        engine, mode=payload.mode, caller=caller, reason=payload.reason)


# ---------------------------------------------------------------- audit (Phase 6) + budgets


@router.get("/audit", response_model=AdminAuditPage)
def audit(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    actor: str | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.list_audit(engine, limit=limit, offset=offset, actor=actor,
                                    action=action, target_type=target_type,
                                    target_id=target_id)


@router.get("/budgets", response_model=AdminBudgetPage)
def list_budgets(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.list_budgets(engine)


@router.put("/budgets", response_model=AdminBudget)
def set_budget(
    payload: AdminBudgetSet,
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
) -> dict:
    return admin_service.set_budget(engine, caller=caller, scope=payload.scope,
                                    entity_id=payload.entity_id,
                                    limit_ms=payload.limit_ms)


@router.delete("/budgets", status_code=204)
def delete_budget(
    caller: Caller = Depends(require_admin),
    engine: Engine = Depends(get_engine),
    scope: str = Query(...),
    entity_id: str = Query(...),
) -> None:
    admin_service.delete_budget(engine, caller=caller, scope=scope, entity_id=entity_id)
    return None


# ---------------------------------------------------------------- providers (read-only)

@router.get("/providers", response_model=list[ProviderInfo])
def providers(
    settings=Depends(get_settings),
    provider=Depends(get_provider),
) -> list[dict]:
    return admin_service.provider_registry(settings, provider)


# ---------------------------------------------------------------- catalogue

@router.get("/catalogue", response_model=AdminCataloguePage)
def list_catalogue(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.catalogue(engine)


@router.post("/catalogue/import", response_model=AdminJobId)
def import_catalogue(payload: CatalogueImportPayload,
                     caller: Caller = Depends(require_admin),
                     engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.catalogue_import(engine, caller, adapter_id=payload.adapter_id,
                                          identifier=payload.identifier)


@router.put("/catalogue/{adapter_id}/enabled", response_model=ConnectorStatus)
def set_connector_enabled(adapter_id: str, payload: ConnectorEnabledPayload,
                          caller: Caller = Depends(require_admin),
                          engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.set_connector_enabled(engine, caller, adapter_id,
                                                enabled=payload.enabled,
                                                reason=payload.reason)


@router.get("/duplicates", response_model=AdminDuplicatePage)
def list_duplicates(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.duplicates(engine)


# ---------------------------------------------------------------- chapters

@router.put("/chapters/{chapter_id}", response_model=ChapterRetitleResult)
def retitle_chapter(chapter_id: str, payload: ChapterRetitle,
                    caller: Caller = Depends(require_admin),
                    engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.retitle_chapter(engine, chapter_id, caller,
                                         title=payload.title,
                                         confidence=payload.confidence,
                                         reason=payload.reason)


@router.put("/chapters/{chapter_id}/narration", response_model=ChapterNarrationResult)
def set_chapter_narration(chapter_id: str, payload: ChapterNarrationSet,
                          caller: Caller = Depends(require_admin),
                          engine: Engine = Depends(get_engine)) -> dict:
    """Force the voice that reads this chapter's prose, or clear the override."""
    return admin_service.set_chapter_narration(
        engine, chapter_id, caller, character_id=payload.character_id,
        reason=payload.reason)


# ---------------------------------------------------------------- characters

@router.get("/characters", response_model=AdminCharactersPage)
def list_characters(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.characters(engine)


@router.post("/characters", response_model=AdminCharactersPage, status_code=201)
def create_character(payload: CreateCharacterPayload,
                     caller: Caller = Depends(require_admin),
                     engine: Engine = Depends(get_engine),
                     provider=Depends(get_provider),
                     settings=Depends(get_settings)) -> dict:
    admin_service.create_character(engine, caller, work_id=payload.work_id,
                                   name=payload.name, role=payload.role,
                                   description=payload.description,
                                   reason=payload.reason,
                                   provider=provider, settings=settings)
    return admin_service.characters(engine)


@router.delete("/works/{work_id}", response_model=AdminWorkDeletion)
def delete_work(work_id: str, payload: WorkDeletePayload | None = None,
                caller: Caller = Depends(require_admin),
                engine: Engine = Depends(get_engine),
                settings=Depends(get_settings)) -> dict:
    """Permanently delete a book: rows, media and source file. Irreversible."""
    return admin_service.delete_work(
        engine, settings, work_id, caller=caller,
        reason=payload.reason if payload else None)


@router.post("/works/{work_id}/voices/recast", response_model=VoiceRecastResult)
def recast_work_voices(work_id: str, payload: VoiceRecastPayload | None = None,
                       caller: Caller = Depends(require_admin),
                       engine: Engine = Depends(get_engine),
                       provider=Depends(get_provider),
                       settings=Depends(get_settings)) -> dict:
    """Re-cast one book's voices for the active engine. Never automatic; per-book."""
    return admin_service.recast_work_voices(
        engine, work_id, caller, provider=provider, settings=settings,
        reason=payload.reason if payload else None)


# ---------------------------------------------------------------- dialogue corrections

@router.post("/chapters/{chapter_id}/corrections", status_code=201)
def create_dialogue_correction(chapter_id: str, payload: DialogueCorrectionPayload,
                               caller: Caller = Depends(require_admin),
                               engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.create_correction(
        engine, caller, chapter_id=chapter_id,
        segment_text_hash=payload.segment_text_hash,
        speaker_name=payload.speaker_name, reason=payload.reason)


@router.get("/dialogue-corrections", response_model=AdminDialogueCorrectionPage)
def list_dialogue_corrections(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.dialogue_corrections(engine)


# ---------------------------------------------------------------- LLM providers / routes

@router.get("/llm/config", response_model=LLMConfigPage)
def llm_config(engine: Engine = Depends(get_engine),
               settings=Depends(get_settings)) -> dict:
    return admin_service.llm_config(engine, settings)


@router.post("/llm/providers", response_model=LLMProviderInfo, status_code=201)
def create_llm_provider(payload: LLMProviderCreate,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine),
                        settings=Depends(get_settings)) -> dict:
    return admin_service.create_llm_provider(
        engine, caller, settings, name=payload.name, kind=payload.kind,
        base_url=payload.base_url, default_model=payload.default_model,
        api_key=payload.api_key, capabilities=payload.capabilities,
        timeout_s=payload.timeout_s, max_tokens=payload.max_tokens,
        context_window=payload.context_window, enabled=payload.enabled)


@router.patch("/llm/providers/{provider_id}", response_model=LLMProviderInfo)
def update_llm_provider(provider_id: str, payload: LLMProviderUpdate,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine),
                        settings=Depends(get_settings)) -> dict:
    return admin_service.update_llm_provider(
        engine, caller, settings, provider_id, changes=payload.model_dump())


@router.delete("/llm/providers/{provider_id}", status_code=204)
def delete_llm_provider(provider_id: str,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine)) -> None:
    admin_service.delete_llm_provider(engine, caller, provider_id)
    return None


@router.post("/llm/providers/{provider_id}/probe", response_model=LLMProbeResult)
def probe_llm_provider(provider_id: str,
                       caller: Caller = Depends(require_admin),
                       engine: Engine = Depends(get_engine),
                       settings=Depends(get_settings)) -> dict:
    return admin_service.probe_llm_provider(engine, caller, settings, provider_id)


@router.get("/llm/providers/{provider_id}/models", response_model=LLMModelsPage)
def list_llm_models(provider_id: str,
                    engine: Engine = Depends(get_engine),
                    settings=Depends(get_settings)) -> dict:
    return admin_service.list_llm_models(engine, settings, provider_id)


@router.put("/llm/routes/{task}", response_model=LLMRouteInfo)
def set_llm_route(task: str, payload: LLMRouteSet,
                  caller: Caller = Depends(require_admin),
                  engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.set_llm_route(
        engine, caller, task, provider_id=payload.provider_id,
        model=payload.model, fallback_provider_id=payload.fallback_provider_id)


@router.get("/tts/config", response_model=TTSConfigPage)
def tts_config(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.tts_config(engine)


@router.post("/tts/providers", response_model=TTSProviderInfo, status_code=201)
def create_tts_provider(payload: TTSProviderCreate,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.create_tts_provider(
        engine, caller, name=payload.name, kind=payload.kind,
        model_dir=payload.model_dir, device=payload.device,
        total_steps=payload.total_steps, enabled=payload.enabled)


@router.patch("/tts/providers/{provider_id}", response_model=TTSProviderInfo)
def update_tts_provider(provider_id: str, payload: TTSProviderUpdate,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.update_tts_provider(
        engine, caller, provider_id, changes=payload.model_dump(exclude_unset=True))


@router.delete("/tts/providers/{provider_id}", status_code=204)
def delete_tts_provider(provider_id: str,
                        caller: Caller = Depends(require_admin),
                        engine: Engine = Depends(get_engine)) -> None:
    admin_service.delete_tts_provider(engine, caller, provider_id)
    return None


@router.put("/tts/routes/{task}", response_model=TTSRouteInfo)
def set_tts_route(task: str, payload: TTSRouteSet,
                  caller: Caller = Depends(require_admin),
                  engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.set_tts_route(
        engine, caller, task, provider_id=payload.provider_id,
        fallback_provider_id=payload.fallback_provider_id)


@router.post("/llm/routes/{task}/probe", response_model=LLMProbeResult)
def probe_llm_route(task: str,
                    engine: Engine = Depends(get_engine),
                    settings=Depends(get_settings)) -> dict:
    return admin_service.probe_llm_route(engine, settings, task)


@router.put("/llm/shared-access", response_model=LLMSharedAccessInfo)
def set_llm_shared_access(payload: LLMSharedAccessSet,
                          caller: Caller = Depends(require_admin),
                          engine: Engine = Depends(get_engine),
                          settings=Depends(get_settings)) -> dict:
    return admin_service.set_llm_shared_access(
        engine, caller, settings, enabled=payload.enabled, reason=payload.reason)


@router.get("/quota", response_model=SharedModelQuotaPage)
def shared_model_quota(engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.shared_model_quota(engine)


@router.put("/quota", response_model=SharedModelQuotaInfo)
def set_shared_model_quota(payload: SharedModelQuotaSet,
                          caller: Caller = Depends(require_admin),
                          engine: Engine = Depends(get_engine)) -> dict:
    return admin_service.set_shared_model_quota(
        engine, caller, books_per_week=payload.books_per_week,
        chapters_per_day=payload.chapters_per_day, reason=payload.reason)


@router.post("/llm/users/{user_id}/probe", response_model=LLMProbeResult)
def probe_user_llm_config(user_id: str,
                          caller: Caller = Depends(require_admin),
                          engine: Engine = Depends(get_engine),
                          settings=Depends(get_settings)) -> dict:
    return admin_service.probe_user_llm_config(engine, caller, settings, user_id)
