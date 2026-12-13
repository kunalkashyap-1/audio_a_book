"""Admin use cases: queue operations, catalogue controls, feature flags and provider registry.

Routers authorise and delegate here; all persistence goes through ``aab_db``. Every mutation
appends an ``admin_audit`` row in the same transaction as the change, so a failure never leaves
an untracked action behind.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

import aab_catalogue
import aab_db as db
from aab_core import Conflict, NotFound, Settings, directory_size, secretbox
from aab_llm import registry as llm_registry
from services.api.dependencies import Caller
from services.api.services import quota as quota_service


def actor_of(caller: Caller) -> str:
    return f"user:{caller.user_id}" if caller.user_id else "operator"


def _job(row: dict, event_counts: dict[str, int] | None = None) -> dict:
    return {
        "id": row["id"], "kind": row["kind"], "state": row["state"],
        "target_type": row["target_type"], "target_id": row["target_id"],
        "priority": row["priority"], "attempts": row["attempts"],
        "max_attempts": row["max_attempts"], "progress": row["progress"],
        "total": row["total"], "error": row["error"],
        "lease_owner": row["lease_owner"],
        # Counts for the list badge (provider fallbacks are otherwise only visible in
        # the per-job timeline).
        "event_counts": event_counts or {},
        # Who asked for the job and where the request came from (audit trail).
        "requested_by": row.get("requested_by"),
        "request_ip": row.get("request_ip"),
        "request_user_agent": row.get("request_user_agent"),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def _work(row: dict) -> dict:
    return {
        "id": row["id"], "title": row["title"], "author": row["author"],
        "language": row["language"], "rights_basis": row["rights_basis"],
        "shareable": bool(row["shareable"]), "owner_id": row["owner_id"],
        "owner_email": row.get("owner_email"),
        "status": row["status"], "chapters": int(row["chapters"]),
        "created_at": row["created_at"],
        "voice_model_family": row.get("voice_model_family"),
        "voice_count": int(row.get("voice_count") or 0),
        "series_id": row.get("series_id"),
        "series_title": row.get("series_title"),
        "series_position": row.get("series_position"),
    }


def _action(row: dict) -> dict:
    return {
        "id": row["id"], "actor": row["actor"], "action": row["action"],
        "target_type": row["target_type"], "target_id": row["target_id"],
        "before": row["before"], "after": row["after"], "reason": row["reason"],
        "created_at": row["created_at"],
    }


# ---------------------------------------------------------------- provider registry (read-only)

def _provider_info(source: Any, *, active: bool, note: str | None) -> dict:
    if isinstance(source, type):
        capabilities = {
            "kind": "tts",
            "languages": ["en"],
            "max_chars_per_line": source.max_chars_per_line,
            "sample_rates": [source.sample_rate],
            "weights_sha256": getattr(source, "weights_sha256", "unknown"),
        }
    else:
        capabilities = source.capabilities()
    return {
        "id": source.id,
        "model_id": source.model_id,
        "model_version": source.model_version,
        "active": active,
        "capabilities": capabilities,
        "presets": len(source.presets),
        "note": note,
    }


def provider_registry(settings: Settings, active_provider: Any) -> list[dict]:
    """The two implemented local providers. No cloud provider is wired in at launch."""
    from aab_providers.fake import FakeProvider
    from aab_providers.kokoro import KokoroProvider

    weights = list(settings.models_dir.glob("kokoro-v1.0*.onnx"))
    info = [
        _provider_info(active_provider, active=True, note="selected by AAB_TTS_PROVIDER"),
    ]
    if active_provider.model_id != FakeProvider.model_id:
        info.append(_provider_info(FakeProvider, active=False,
                                   note="deterministic fallback, always available"))
    if active_provider.model_id != KokoroProvider.model_id:
        note = ("weights present" if weights else
                "weights missing — run scripts/setup_tts.sh")
        info.append(_provider_info(KokoroProvider, active=False, note=note))
    return info


# ---------------------------------------------------------------- overview

def overview(engine: Engine, settings: Settings, provider: Any) -> dict:
    with engine.connect() as conn:
        queue = db.queue_depth(conn)
        jobs = db.jobs_by_state(conn)
        works = db.works_by_status(conn)
        users = db.count_users(conn)
        actions = db.list_admin_actions(conn, limit=10)
    return {
        "queue": {key: int(value) for key, value in queue.items()},
        "jobs_by_state": jobs,
        "works_by_status": works,
        "users": users,
        "provider": provider_registry(settings, provider)[0],
        "recent_actions": [_action(row) for row in actions],
    }


# ---------------------------------------------------------------- jobs

def list_jobs(engine: Engine, *, state: str | None, kind: str | None,
              limit: int, offset: int) -> dict:
    with engine.connect() as conn:
        page = db.list_jobs(conn, state=state, kind=kind, limit=limit, offset=offset)
        counts = db.job_event_counts(conn, [row["id"] for row in page["items"]])
    return {
        "items": [_job(row, counts.get(row["id"])) for row in page["items"]],
        "total": page["total"], "limit": limit, "offset": offset,
    }


def job_detail(engine: Engine, job_id: str) -> dict:
    with engine.connect() as conn:
        job = db.get_job(conn, job_id)
        events = db.job_timeline(conn, job_id)
        counts = db.job_event_counts(conn, [job_id])
    return {"job": _job(job, counts.get(job_id)), "events": events}


def retry_job(engine: Engine, job_id: str, caller: Caller,
              reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_job(conn, job_id)["state"]
        job = db.admin_retry_job(conn, job_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="job.retry",
            target_type="job", target_id=job_id,
            before={"state": before}, after={"state": job["state"]}, reason=reason,
        )
    return _job(job)


def cancel_job(engine: Engine, job_id: str, caller: Caller,
               reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_job(conn, job_id)["state"]
        job = db.admin_cancel_job(conn, job_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="job.cancel",
            target_type="job", target_id=job_id,
            before={"state": before}, after={"state": job["state"]}, reason=reason,
        )
    return _job(job)


def pause_job(engine: Engine, job_id: str, caller: Caller,
              reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_job(conn, job_id)["state"]
        job = db.admin_pause_job(conn, job_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="job.pause",
            target_type="job", target_id=job_id,
            before={"state": before}, after={"state": job["state"]}, reason=reason,
        )
    return _job(job)


def resume_job(engine: Engine, job_id: str, caller: Caller,
               reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_job(conn, job_id)["state"]
        job = db.admin_resume_job(conn, job_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="job.resume",
            target_type="job", target_id=job_id,
            before={"state": before}, after={"state": job["state"]}, reason=reason,
        )
    return _job(job)


# ---------------------------------------------------------------- works

def list_works(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_all_works(conn)
    return {"items": [_work(row) for row in rows], "total": len(rows)}


def update_work(engine: Engine, work_id: str, caller: Caller, *,
                shareable: bool | None, status: str | None,
                reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_work(conn, work_id)
        work = db.admin_update_work(
            conn, work_id, shareable=shareable, status=status)
        db.record_audit(
            conn, actor=actor_of(caller), action="work.update",
            target_type="work", target_id=work_id,
            before={"shareable": bool(before["shareable"]), "status": before["status"]},
            after={"shareable": bool(work["shareable"]), "status": work["status"]},
            reason=reason,
        )
    # list_all_works adds the chapter count; fetch it for the typed response.
    with engine.connect() as conn:
        row = next((row for row in db.list_all_works(conn) if row["id"] == work_id), None)
    if row is None:  # pragma: no cover - the update above guarantees the row exists
        raise NotFound("work not found")
    return _work(row)


# ---------------------------------------------------------------- series

def list_series(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_series(conn)
    return {"items": rows}


def series(engine: Engine, series_id: str) -> dict:
    with engine.connect() as conn:
        row = next((item for item in db.list_series(conn) if item["id"] == series_id),
                   None)
        if row is None:
            raise NotFound("series not found")
        works = db.linked_works(conn, series_id)
        characters = db.list_series_characters(conn, series_id)
    return {
        "series": row,
        "works": [{"id": work["id"], "title": work["title"],
                   "author": work["author"], "position": work["series_position"]}
                  for work in works],
        "characters": [
            {"id": character["id"], "canonical_name": character["canonical_name"],
             "aliases": character["aliases"] or [],
             "preset_id": character["preset_id"],
             "model_family": character["model_family"],
             "locked": bool(character["locked"])}
            for character in characters
        ],
    }


def link_work_to_series(engine: Engine, work_id: str, caller: Caller, *,
                        title: str | None, author: str | None = None,
                        position: int | None = None, reason: str | None = None,
                        provider=None, settings=None) -> dict:
    """Link a work to a series (creating the series by title), or unlink with no title.

    Linking happens after ingest too: the cast is re-matched immediately and, when an
    engine is available, voices are re-aligned to the series bindings in the same
    transaction. Chapters whose voice revisions changed report as stale.
    """
    with engine.begin() as conn:
        before = db.get_work(conn, work_id)
        series_row = None
        if title and title.strip():
            series_row = db.get_or_create_series(
                conn, title=title.strip(), author=(author or before["author"]))
        db.set_work_series(conn, work_id,
                           series_row["id"] if series_row else None, position)
        if provider is not None:
            traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
            persona_voices = bool(getattr(settings, "persona_voices", True))
            db.ensure_voices(
                conn, work_id, provider.model_id, provider.presets,
                voice_traits=traits, persona_voices=persona_voices,
                language=before.get("language"))
        after = db.get_work(conn, work_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="work.series.set",
            target_type="work", target_id=work_id,
            before={"series_id": before.get("series_id"),
                    "series_position": before.get("series_position")},
            after={"series_id": after.get("series_id"),
                   "series_position": after.get("series_position")},
            reason=reason,
        )
        row = next((item for item in db.list_all_works(conn) if item["id"] == work_id),
                   None)
    if row is None:  # pragma: no cover - the update above guarantees the row exists
        raise NotFound("work not found")
    return _work(row)


def merge_series_characters(engine: Engine, series_id: str, source_id: str,
                            target_id: str, caller: Caller,
                            reason: str | None = None) -> dict:
    with engine.begin() as conn:
        db.get_series(conn, series_id)
        db.merge_series_characters(conn, source_id, target_id)
        db.record_audit(
            conn, actor=actor_of(caller), action="series.character.merge",
            target_type="series", target_id=series_id,
            before={"source": source_id}, after={"into": target_id}, reason=reason,
        )
    return series(engine, series_id)


# ---------------------------------------------------------------- feature flags

def list_flags(engine: Engine) -> list[dict]:
    with engine.connect() as conn:
        return db.list_flags(conn)


def set_flag(engine: Engine, key: str, value: Any, caller: Caller,
             reason: str | None = None) -> dict:
    with engine.begin() as conn:
        previous = db.get_flag_value(conn, key)
        flag = db.set_flag(conn, key=key, value=value)
        db.record_audit(
            conn, actor=actor_of(caller), action="flag.set",
            target_type="flag", target_id=key,
            before={"value": previous}, after={"value": value}, reason=reason,
        )
    return flag


def delete_flag(engine: Engine, key: str, caller: Caller,
                reason: str | None = None) -> None:
    with engine.begin() as conn:
        if not db.delete_flag(conn, key):
            raise NotFound("feature flag not found")
        db.record_audit(
            conn, actor=actor_of(caller), action="flag.delete",
            target_type="flag", target_id=key, reason=reason,
        )


# ---------------------------------------------------------------- audit

def recent_actions(engine: Engine, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        return [_action(row) for row in db.list_admin_actions(conn, limit=limit)]


# ---------------------------------------------------------------- audit browsing (Phase 6) + budgets


def list_audit(engine: Engine, *, limit: int = 50, offset: int = 0,
               actor: str | None = None, action: str | None = None,
               target_type: str | None = None, target_id: str | None = None) -> dict:
    with engine.connect() as conn:
        rows, total = db.list_audit(conn, limit=limit, offset=offset, actor=actor,
                                    action=action, target_type=target_type,
                                    target_id=target_id)
    return {"items": [_action(row) for row in rows], "total": total}


def _budget(row: dict, conn) -> dict:
    return {**row,
            "used_ms": db.spend_total_ms(conn, scope=row["scope"],
                                         entity_id=row["entity_id"])}


def list_budgets(engine: Engine) -> dict:
    with engine.connect() as conn:
        return {"items": [_budget(row, conn) for row in db.list_budgets(conn)]}


def set_budget(engine: Engine, *, caller: Caller, scope: str, entity_id: str,
               limit_ms: int) -> dict:
    with engine.begin() as conn:
        before = db.get_budget(conn, scope=scope, entity_id=entity_id)
        budget = db.set_budget(conn, scope=scope, entity_id=entity_id, limit_ms=limit_ms)
        db.record_audit(conn, actor=actor_of(caller), action="budget.set",
                        target_type="budgets", target_id=f"{scope}:{entity_id}",
                        before={"limit_ms": before["limit_ms"]} if before else None,
                        after={"limit_ms": limit_ms})
        return _budget(budget, conn)


def delete_budget(engine: Engine, *, caller: Caller, scope: str,
                  entity_id: str) -> None:
    with engine.begin() as conn:
        db.delete_budget(conn, scope=scope, entity_id=entity_id)
        db.record_audit(conn, actor=actor_of(caller), action="budget.delete",
                        target_type="budgets", target_id=f"{scope}:{entity_id}")


# ---------------------------------------------------------------- kill switch

def kill_switch(engine: Engine) -> dict:
    with engine.connect() as conn:
        mode = db.get_kill_switch(conn)
        updated = next(
            (flag["updated_at"] for flag in db.list_flags(conn)
             if flag["key"] == db.KILL_SWITCH_KEY), None)
    return {"mode": mode, "updated_at": updated}


def set_kill_switch(engine: Engine, *, mode: str, caller: Caller,
                    reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_kill_switch(conn)
        flag = db.set_kill_switch(conn, mode)
        db.record_audit(
            conn, actor=actor_of(caller), action="kill_switch.set",
            target_type="config", target_id=db.KILL_SWITCH_KEY,
            before={"mode": before}, after={"mode": mode}, reason=reason,
        )
    return {"mode": flag["value"], "updated_at": flag["updated_at"]}


# ---------------------------------------------------------------- catalogue

def catalogue(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_connectors(conn)
    by_id = {row["adapter_id"]: row for row in rows}
    connectors = []
    for adapter_id, adapter in aab_catalogue.ADAPTERS.items():
        row = by_id.get(adapter_id)
        connectors.append({
            "id": row["id"] if row else adapter_id,
            "name": adapter.name,
            "adapter_id": adapter_id,
            "enabled": bool(row["enabled"]) if row else True,
            "health_status": row["health_status"] if row else None,
            "last_run_at": row["last_run_at"].isoformat() if row and row["last_run_at"] else None,
        })
    return {"connectors": connectors}


def catalogue_import(engine: Engine, caller: Caller, *, adapter_id: str,
                     identifier: str) -> dict:
    if aab_catalogue.get_adapter(adapter_id) is None:
        raise NotFound("catalogue adapter not found")
    with engine.begin() as conn:
        job_id, created = db.enqueue(
            conn, kind="catalogue.import", target_type="catalogue",
            target_id=f"{adapter_id}:{identifier}", priority=40,
            idempotency_key=f"catalogue:{adapter_id}:{identifier}")
        db.record_audit(conn, actor=actor_of(caller), action="catalogue.import",
                        target_type="catalogue", target_id=identifier,
                        reason="admin trigger")
    return {"job_id": job_id, "created": created}


def set_connector_enabled(engine: Engine, caller: Caller, adapter_id: str, *,
                          enabled: bool, reason: str | None = None) -> dict:
    if aab_catalogue.get_adapter(adapter_id) is None:
        raise NotFound("catalogue adapter not found")
    with engine.begin() as conn:
        before = db.get_connector(conn, adapter_id)
        db.set_connector_enabled(conn, adapter_id, enabled)
        db.record_audit(conn, actor=actor_of(caller),
                        action="catalogue.connector.set_enabled",
                        target_type="catalogue", target_id=adapter_id,
                        before={"enabled": bool(before["enabled"]) if before else True},
                        after={"enabled": bool(enabled)}, reason=reason)
    return {"adapter_id": adapter_id, "enabled": bool(enabled)}


def duplicates(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_duplicate_candidates(conn, limit=200)
    return {"duplicates": [{"id": row["id"], "revision_id": row["revision_id"],
                            "candidate_id": row["candidate_id"],
                            "similarity": row["similarity"]} for row in rows]}


def retitle_chapter(engine: Engine, chapter_id: str, caller: Caller, *,
                    title: str, confidence: float | None = None,
                    reason: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.get_chapter(conn, chapter_id)
        row = db.update_chapter(conn, chapter_id, title=title, confidence=confidence)
        db.record_audit(conn, actor=actor_of(caller), action="chapter.retitle",
                        target_type="chapter", target_id=chapter_id,
                        before={"title": before["title"], "confidence": before["confidence"]},
                        after={"title": row["title"], "confidence": row["confidence"]},
                        reason=reason)
    return {"chapter_id": row["id"], "title": row["title"], "confidence": row["confidence"]}


def set_chapter_narration(engine: Engine, chapter_id: str, caller: Caller, *,
                          character_id: str | None, reason: str | None = None) -> dict:
    """Pin one chapter's narrative voice to a cast member, or clear the pin.

    The override is stored by work and chapter ordinal, so it survives reprocessing: a
    new revision creates new chapter ids but keeps the same ordinals.
    """
    with engine.begin() as conn:
        chapter = db.get_chapter(conn, chapter_id)
        work = db.work_for_chapter(conn, chapter_id)
        before = db.get_narration_override(conn, work["id"], chapter["ordinal"])
        name = None
        if character_id:
            characters = db.list_characters(conn, work["id"])
            character = next((row for row in characters if row["id"] == character_id), None)
            if character is None:
                raise NotFound("character not found in this work")
            name = character["canonical_name"]
            db.set_narration_override(conn, work["id"], chapter["ordinal"], character_id)
        else:
            db.clear_narration_override(conn, work["id"], chapter["ordinal"])
        db.record_audit(
            conn, actor=actor_of(caller), action="chapter.narration_voice",
            target_type="chapter", target_id=chapter_id,
            before={"character_id": before["character_id"] if before else None},
            after={"character_id": character_id}, reason=reason)
    return {"chapter_id": chapter_id, "override_character_id": character_id,
            "override_character_name": name, "cleared": not character_id}


# ---------------------------------------------------------------- characters

def characters(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_characters(conn)
    return {"characters": [
        {"id": row["id"], "work_id": row["work_id"], "name": row["name"],
         "role": row["role"], "aliases": row["aliases"] or [],
         "evidence": row["evidence"] or [], "confidence": row["confidence"],
         "status": row["status"]}
        for row in rows
    ]}


def create_character(engine: Engine, caller: Caller, *, work_id: str, name: str,
                     role: str | None = None, description: str | None = None,
                     reason: str | None = None, provider=None, settings=None) -> dict:
    with engine.begin() as conn:
        work = db.get_work(conn, work_id)  # NotFound for unknown work
        existing = next((r for r in db.list_characters(conn, work_id=work_id)
                         if r["name"] == name), None)
        if existing:
            raise Conflict("character already exists")
        rows = db.insert_characters(conn, work_id, [{
            "name": name, "role": role, "description": description,
            "persona": {"role": role or "character", "origin": "manual",
                        "verified_by": "manual"},
            "origin": "manual", "verified_by": "manual",
        }])
        row = rows[0] if rows else db.list_characters(conn, work_id=work_id)[-1]
        db.record_audit(conn, actor=actor_of(caller), action="character.create",
                        target_type="character", target_id=row["id"], reason=reason)
        if provider is not None:
            # Without a voice profile the character is invisible in book_detail and would
            # never receive dialogue. Manual rows stay locked against future re-ingests.
            traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
            db.ensure_voices(
                conn, work_id, provider.model_id, provider.presets,
                voice_traits=traits,
                persona_voices=bool(getattr(settings, "persona_voices", True)),
                language=work.get("language"),
            )
    return {"id": row["id"], "work_id": work_id, "name": row["name"]}


# ---------------------------------------------------------------- dialogue corrections

def dialogue_corrections(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = db.list_dialogue_corrections(conn)
    return {"corrections": [
        {"id": row["id"], "work_id": row["work_id"],
         "segment_text_hash": row["segment_text_hash"],
         "speaker_name": row["speaker_name"], "reason": row["reason"],
         "created_at": row["created_at"].isoformat()}
        for row in rows
    ]}


def create_correction(engine: Engine, caller: Caller, *, chapter_id: str,
                      segment_text_hash: str, speaker_name: str,
                      reason: str | None = None) -> dict:
    """Record a human re-speaking of a dialogue segment; ingest applies it (B-5)."""
    with engine.begin() as conn:
        chapter = db.get_chapter(conn, chapter_id)
        revision = db.get_revision(conn, chapter["revision_id"])
        row = db.record_dialogue_correction(
            conn, work_id=revision["work_id"],
            segment_text_hash=segment_text_hash, speaker_name=speaker_name,
            reason=reason)
        db.record_audit(conn, actor=actor_of(caller), action="dialogue.correction",
                        target_type="chapter", target_id=chapter_id, reason=reason)
    return row


# ---------------------------------------------------------------- LLM providers / routes

def _provider_hint(row: dict, settings: Settings) -> str | None:
    """Last four characters of a stored key, for operator recognition only."""
    if not row.get("api_key_enc"):
        return None
    try:
        key = secretbox.decrypt(row["api_key_enc"], home=settings.home,
                                configured=settings.secrets_key)
    except secretbox.SecretError:
        return "unreadable"
    return f"…{key[-4:]}" if len(key) >= 4 else "set"


def _llm_provider_info(row: dict, settings: Settings) -> dict:
    return {
        "id": row["id"], "name": row["name"], "kind": row["kind"],
        "base_url": row["base_url"], "default_model": row["default_model"],
        "has_key": bool(row.get("api_key_enc")),
        "key_hint": _provider_hint(row, settings),
        "capabilities": row.get("capabilities") or {},
        "timeout_s": float(row["timeout_s"]), "max_tokens": int(row["max_tokens"]),
        "context_window": row.get("context_window"),
        "enabled": bool(row["enabled"]), "updated_at": row["updated_at"],
    }


def _provider_audit(row: dict | None) -> dict | None:
    """Never put a key or ciphertext in the audit trail."""
    if row is None:
        return None
    return {"name": row["name"], "kind": row["kind"], "base_url": row["base_url"],
            "default_model": row["default_model"], "enabled": bool(row["enabled"]),
            "has_key": bool(row.get("api_key_enc")),
            "timeout_s": float(row["timeout_s"]), "max_tokens": int(row["max_tokens"]),
            "context_window": row.get("context_window")}


def llm_config(engine: Engine, settings: Settings) -> dict:
    with engine.connect() as conn:
        providers = db.list_llm_providers(conn)
        routes = db.list_llm_routes(conn)
        shared_access = db.llm_shared_access(conn)
        user_configs = [_admin_user_llm_info(row, settings)
                        for row in db.list_user_llm_configs(conn)]
    by_id = {row["id"]: row for row in providers}
    out_routes = []
    for task in db.LLM_TASKS:
        route = routes.get(task)
        if not route:
            continue
        out_routes.append({
            "task": task, "provider_id": route["provider_id"],
            "provider_name": (by_id.get(route["provider_id"]) or {}).get("name", "missing"),
            "model": route.get("model"),
            "fallback_provider_id": route.get("fallback_provider_id"),
            "fallback_provider_name": (by_id.get(route["fallback_provider_id"]) or {}).get("name")
            if route.get("fallback_provider_id") else None,
            "updated_at": route["updated_at"],
        })
    return {"providers": [_llm_provider_info(row, settings) for row in providers],
            "routes": out_routes, "tasks": list(db.LLM_TASKS),
            "shared_access": shared_access,
            "user_configs": user_configs}


def _admin_user_llm_info(row: dict, settings: Settings) -> dict:
    return {
        "user_id": row["id"], "email": row["email"], "role": row["role"],
        "kind": row["kind"], "base_url": row["base_url"], "model": row["model"],
        "has_key": bool(row.get("api_key_enc")),
        "key_hint": _provider_hint(row, settings),
        "timeout_s": float(row["timeout_s"]), "max_tokens": int(row["max_tokens"]),
        "context_window": row.get("context_window"),
        "enabled": bool(row.get("enabled", True)),
        "updated_at": row["updated_at"],
    }


def set_llm_shared_access(engine: Engine, caller: Caller, settings: Settings, *,
                          enabled: bool, reason: str | None) -> dict:
    with engine.begin() as conn:
        before = db.llm_shared_access(conn)
        row = db.set_flag(conn, key=db.LLM_SHARED_ACCESS_KEY,
                          value={"enabled": bool(enabled)})
        db.record_audit(
            conn, actor=actor_of(caller), action="llm.shared_access",
            target_type="feature_flag", target_id=db.LLM_SHARED_ACCESS_KEY,
            before={"enabled": before}, after={"enabled": bool(enabled)},
            reason=reason)
    return {"key": row["key"], "enabled": bool(enabled),
            "updated_at": row["updated_at"]}


def probe_user_llm_config(engine: Engine, caller: Caller, settings: Settings,
                          user_id: str) -> dict:
    """Operator test for an account's private provider; the key stays server-side."""
    from services.api.services import me as me_service

    with engine.begin() as conn:
        db.get_user(conn, user_id)
        db.record_audit(conn, actor=actor_of(caller),
                        action="llm.user_probe", target_type="user",
                        target_id=user_id, reason="admin")
    return me_service.probe_user_config(engine, settings, user_id)


def shared_model_quota(engine: Engine) -> dict:
    """Global allowance plus each account's current shared-model usage."""
    with engine.connect() as conn:
        limits = db.shared_model_limits(conn)
        items = []
        for user in db.list_users(conn):
            config = db.get_user_llm_config(conn, user["id"])
            books = db.book_quota_usage(conn, user["id"])
            chapters = db.chapter_quota_usage(conn, user["id"])
            items.append({
                "user_id": user["id"], "email": user["email"],
                "role": user["role"],
                "own_provider": bool(config and config.get("enabled", True)),
                "books_used": books["used"],
                "book_resets_at": quota_service.as_utc(books["resets_at"]),
                "chapters_used": chapters["used"],
                "chapter_resets_at": quota_service.as_utc(chapters["resets_at"]),
            })
    return {"limits": limits, "items": items}


def set_shared_model_quota(engine: Engine, caller: Caller, *,
                           books_per_week: int, chapters_per_day: int,
                           reason: str | None) -> dict:
    with engine.begin() as conn:
        before = db.shared_model_limits(conn)
        after = db.set_shared_model_limits(
            conn, books_per_week=books_per_week,
            chapters_per_day=chapters_per_day)
        db.record_audit(
            conn, actor=actor_of(caller), action="quota.set",
            target_type="feature_flag", target_id="shared_model_quota",
            before=before, after=after, reason=reason)
    return after


def create_llm_provider(engine: Engine, caller: Caller, settings: Settings, *,
                        name: str, kind: str, base_url: str, default_model: str,
                        api_key: str | None = None, capabilities: dict | None = None,
                        timeout_s: float = 90.0, max_tokens: int = 1200,
                        context_window: int | None = None,
                        enabled: bool = True) -> dict:
    encrypted = (secretbox.encrypt(api_key, home=settings.home,
                                   configured=settings.secrets_key)
                 if api_key else None)
    with engine.begin() as conn:
        row = db.create_llm_provider(
            conn, name=name, kind=kind, base_url=base_url, default_model=default_model,
            api_key_enc=encrypted, capabilities=capabilities or {},
            timeout_s=timeout_s, max_tokens=max_tokens,
            context_window=context_window, enabled=enabled)
        db.record_audit(conn, actor=actor_of(caller), action="llm.provider.create",
                        target_type="llm_provider", target_id=row["id"],
                        after=_provider_audit(row), reason="admin")
    return _llm_provider_info(row, settings)


def update_llm_provider(engine: Engine, caller: Caller, settings: Settings,
                        provider_id: str, *, changes: dict) -> dict:
    with engine.begin() as conn:
        before = db.get_llm_provider(conn, provider_id)
        # context_window=None is meaningful: it clears the override and re-enables
        # automatic discovery. Every other optional field treats None as "leave as is".
        payload = {key: value for key, value in changes.items()
                   if (value is not None or key == "context_window")
                   and key not in {"api_key", "clear_key"}}
        if changes.get("clear_key"):
            payload["api_key_enc"] = None
        elif changes.get("api_key"):
            payload["api_key_enc"] = secretbox.encrypt(
                changes["api_key"], home=settings.home,
                configured=settings.secrets_key)
        row = db.update_llm_provider(conn, provider_id, payload)
        db.record_audit(conn, actor=actor_of(caller), action="llm.provider.update",
                        target_type="llm_provider", target_id=provider_id,
                        before=_provider_audit(before), after=_provider_audit(row),
                        reason="admin")
    return _llm_provider_info(row, settings)


def delete_llm_provider(engine: Engine, caller: Caller, provider_id: str) -> None:
    with engine.begin() as conn:
        before = db.get_llm_provider(conn, provider_id)
        db.delete_llm_provider(conn, provider_id)
        db.record_audit(conn, actor=actor_of(caller), action="llm.provider.delete",
                        target_type="llm_provider", target_id=provider_id,
                        before=_provider_audit(before), reason="admin")


def set_llm_route(engine: Engine, caller: Caller, task: str, *,
                  provider_id: str, model: str | None = None,
                  fallback_provider_id: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.list_llm_routes(conn).get(task)
        row = db.set_llm_route(conn, task, provider_id=provider_id, model=model,
                               fallback_provider_id=fallback_provider_id)
        db.record_audit(conn, actor=actor_of(caller), action="llm.route.set",
                        target_type="llm_task", target_id=task,
                        before=({k: before.get(k) for k in
                                 ("provider_id", "model", "fallback_provider_id")}
                                if before else None),
                        after={"provider_id": row["provider_id"], "model": row["model"],
                               "fallback_provider_id": row["fallback_provider_id"]},
                        reason="admin")
        providers = {p["id"]: p for p in db.list_llm_providers(conn)}
    return {
        "task": task, "provider_id": row["provider_id"],
        "provider_name": (providers.get(row["provider_id"]) or {}).get("name", "missing"),
        "model": row["model"],
        "fallback_provider_id": row["fallback_provider_id"],
        "fallback_provider_name": (providers.get(row["fallback_provider_id"]) or {}).get("name")
        if row["fallback_provider_id"] else None,
        "updated_at": row["updated_at"],
    }


def _build_row_provider(row: dict, settings: Settings, model: str | None = None):
    return llm_registry.build_provider(row, settings, model or row["default_model"] or "")


def probe_llm_provider(engine: Engine, caller: Caller, settings: Settings,
                       provider_id: str) -> dict:
    with engine.connect() as conn:
        row = db.get_llm_provider(conn, provider_id)
    provider = _build_row_provider(row, settings)
    if provider is None:
        return {"ok": False, "error": "unreadable_key"}
    started = time.monotonic()
    ok, error = provider.probe() if hasattr(provider, "probe") else (
        provider.is_available(), "")
    result = {"ok": ok, "error": error or None,
              "latency_ms": int((time.monotonic() - started) * 1000)}
    if not ok:
        return result

    probe_reasoning = getattr(provider, "probe_reasoning", None)
    if not callable(probe_reasoning):
        return result
    try:
        report = probe_reasoning()
    except Exception as exc:  # the provider is reachable; keep the probe result useful
        report = {"reasoning_off": None, "error": type(exc).__name__}
    result["reasoning"] = report
    knob = (report or {}).get("reasoning_off")
    current = dict(row.get("capabilities") or {})
    capabilities = dict(current)
    if knob:
        capabilities["reasoning_off"] = knob
    elif current.get("reasoning_off"):
        # A provider can be upgraded or re-routed. Only clear the stored knob when the
        # probe actually tested it and saw reasoning still emitted. A timeout, an auth
        # error, or a missing result is inconclusive and must not erase a working setting.
        tested = (report or {}).get("knobs", {}).get(current["reasoning_off"])
        if (isinstance(tested, dict) and tested.get("ok")
                and (tested.get("reasoning_chars") or 0) > 0):
            capabilities.pop("reasoning_off", None)
    if capabilities != current:
        with engine.begin() as conn:
            updated = db.update_llm_provider(conn, provider_id,
                                             {"capabilities": capabilities})
            db.record_audit(conn, actor=actor_of(caller),
                            action="llm.provider.reasoning_probe",
                            target_type="llm_provider", target_id=provider_id,
                            before={"capabilities": current},
                            after={"capabilities": updated.get("capabilities") or {}},
                            reason="admin")
    return result


def list_llm_models(engine: Engine, settings: Settings, provider_id: str) -> dict:
    with engine.connect() as conn:
        row = db.get_llm_provider(conn, provider_id)
    provider = _build_row_provider(row, settings)
    return {"models": provider.list_models() if provider is not None else []}


def probe_llm_route(engine: Engine, settings: Settings, task: str) -> dict:
    """Exercise the configured chain with a tiny chat; auth failures never fall through."""
    config = llm_registry.load(engine, settings)
    chain = config.chain(task)
    if not chain:
        return {"ok": False, "error": "unconfigured"}
    last_error = "unreachable"
    for row, model in chain:
        provider = llm_registry.build_provider(row, settings, model)
        if provider is None:
            last_error = "unreadable_key"
            continue
        ok, error = provider.probe() if hasattr(provider, "probe") else (
            provider.is_available(), "")
        if not ok:
            last_error = error or "unreachable"
            if last_error == "auth":
                break
            continue
        started = time.monotonic()
        try:
            client = llm_registry.ChatClient(provider)
            client.chat([{"role": "user", "content": "Reply with the single word: ok"}],
                        options={"temperature": 0, "max_tokens": 16})
        except Exception as exc:
            last_error = type(exc).__name__
            continue
        meta = client.meta
        return {"ok": True, "error": None,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "served_model": meta.get("served_model"),
                "routed_via": meta.get("routed_via")}
    return {"ok": False, "error": last_error}


# ---------------------------------------------------------------- TTS providers / routes

_TTS_MODEL_IDS = {"kokoro": "kokoro-82m", "supertonic3": "supertonic-3",
                  "fake": "fake-formant"}


def _tts_provider_info(row: dict) -> dict:
    kind = str(row.get("kind") or "").lower()
    return {"id": row["id"], "name": row["name"], "kind": kind,
            "model_dir": row.get("model_dir"), "device": row.get("device"),
            "total_steps": int(row.get("total_steps") or 8),
            "enabled": bool(row.get("enabled")), "updated_at": row["updated_at"],
            # Render keys use model_family; matching is how we know a book is cast for
            # this engine. ``auto`` has no single model id.
            "model_id": _TTS_MODEL_IDS.get(kind)}


def _jsonable(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {key: (value.isoformat() if hasattr(value, "isoformat") else value)
            for key, value in dict(row).items()}


def _tts_audit(row: dict | None) -> dict | None:
    """JSON-safe audit snapshot; no timestamps."""
    if row is None:
        return None
    info = _tts_provider_info(row)
    info.pop("updated_at", None)
    return info


def tts_config(engine: Engine) -> dict:
    from aab_providers.device import AUTO, ort_gpu_usable, gpu_hardware_present
    from aab_tts import registry as tts_registry

    with engine.connect() as conn:
        providers = db.list_tts_providers(conn)
        routes = db.list_tts_routes(conn)
    by_id = {row["id"]: row for row in providers}
    out_routes = []
    for task in db.TTS_TASKS:
        route = routes.get(task)
        if not route:
            continue
        out_routes.append({
            "task": task, "provider_id": route["provider_id"],
            "provider_name": (by_id.get(route["provider_id"]) or {}).get("name", "missing"),
            "fallback_provider_id": route.get("fallback_provider_id"),
            "fallback_provider_name":
                (by_id.get(route["fallback_provider_id"]) or {}).get("name")
                if route.get("fallback_provider_id") else None,
            "updated_at": route["updated_at"],
        })
    return {
        "providers": [_tts_provider_info(row) for row in providers],
        "routes": out_routes,
        "tasks": list(db.TTS_TASKS),
        "kinds": list(db.TTS_KINDS),
        "devices": list(db.TTS_DEVICES),
        "gpu_available": ort_gpu_usable(),
        "gpu_hardware": gpu_hardware_present(),
        "default_device": AUTO,
    }


def create_tts_provider(engine: Engine, caller: Caller, *, name: str, kind: str,
                        model_dir: str | None = None, device: str | None = None,
                        total_steps: int = 8, enabled: bool = True) -> dict:
    with engine.begin() as conn:
        row = db.create_tts_provider(
            conn, name=name, kind=kind, model_dir=model_dir, device=device,
            total_steps=total_steps, enabled=enabled)
        db.record_audit(conn, actor=actor_of(caller), action="tts.provider.create",
                        target_type="tts_provider", target_id=row["id"],
                        after=_tts_audit(row), reason="admin")
    return _tts_provider_info(row)


def update_tts_provider(engine: Engine, caller: Caller, provider_id: str, *,
                        changes: dict) -> dict:
    with engine.begin() as conn:
        before = db.get_tts_provider(conn, provider_id)
        payload = {k: v for k, v in changes.items() if k in {
            "name", "kind", "model_dir", "device", "total_steps", "enabled"}}
        # model_dir=None clears the override; unset keys are absent (exclude_unset).
        row = db.update_tts_provider(conn, provider_id, payload)
        db.record_audit(conn, actor=actor_of(caller), action="tts.provider.update",
                        target_type="tts_provider", target_id=provider_id,
                        before=_tts_audit(before), after=_tts_audit(row),
                        reason="admin")
    return _tts_provider_info(row)


def delete_tts_provider(engine: Engine, caller: Caller, provider_id: str) -> None:
    with engine.begin() as conn:
        before = db.get_tts_provider(conn, provider_id)
        db.delete_tts_provider(conn, provider_id)
        db.record_audit(conn, actor=actor_of(caller), action="tts.provider.delete",
                        target_type="tts_provider", target_id=provider_id,
                        before=_tts_audit(before), reason="admin")


def delete_work(engine: Engine, settings: Settings, work_id: str, *,
                caller: Caller, reason: str | None = None) -> dict:
    """Permanently delete one book, its files and every row derived from it.

    Admin-only and irreversible (there is no trash): the work row, revisions,
    chapters, segments, renders, jobs, cast, voices and per-user library/progress
    state are removed, then the media directory and source files. The audit trail
    is kept, with the deleted work's summary in ``before``.
    """
    with engine.begin() as conn:
        before = _jsonable(db.get_work(conn, work_id))
        result = db.delete_work(conn, work_id)
        db.record_audit(conn, actor=actor_of(caller), action="work.delete",
                        target_type="work", target_id=work_id,
                        before=before, after=None,
                        reason=reason or "admin permanent delete")

    media_root = settings.media_dir.resolve()
    work_dir = (settings.media_dir / "books" / work_id)
    if work_dir.resolve().is_relative_to(media_root) and work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    removed_files = 0
    for path_value in result["file_paths"]:
        path = Path(path_value)
        if not path.is_absolute():
            path = settings.media_dir / path
        path = path.resolve()
        # Never let a stored path escape the media dir or the app home.
        if not (path.is_relative_to(media_root)
                or path.is_relative_to(settings.home.resolve())):
            continue
        if path.is_file():
            path.unlink(missing_ok=True)
            removed_files += 1
    return {"work_id": work_id, "title": result["title"], "deleted": True,
            "files_removed": removed_files}


def recast_work_voices(engine: Engine, work_id: str, caller: Caller, *,
                       provider, settings, reason: str | None = None) -> dict:
    """Re-cast every voice profile of one book for the active TTS engine.

    Operator-triggered only, per book. Nothing is re-cast automatically on an engine
    switch; without this action a profile keeps its old preset, which an engine that does
    not know it silently renders with its default voice. Profiles are re-assigned (base
    and every character, including manual/locked rows) from the current engine's bank,
    revisions are bumped so render keys change, and existing audio is left intact — stale
    chapters must be re-rendered to sound different. Atomic with the audit row.
    """
    with engine.connect() as conn:
        work = db.get_work(conn, work_id)  # NotFound for unknown work
        before = {(p["character_id"] or "base"): _jsonable(p)
                  for p in db.list_voice_profiles(conn, work_id)}
    presets = [str(p) for p in (getattr(provider, "presets", None) or [])] or ["default"]
    model_family = str(getattr(provider, "model_id", None) or "unknown")
    engine_id = str(getattr(provider, "id", None) or "unknown")
    traits = provider.voice_traits() if hasattr(provider, "voice_traits") else {}
    persona_voices = bool(getattr(settings, "persona_voices", True))
    with engine.begin() as conn:
        db.ensure_voices(conn, work_id, model_family, presets,
                         voice_traits=traits, persona_voices=persona_voices, force=True,
                         language=work.get("language"))
        after_rows = db.list_voice_profiles(conn, work_id)
        after = {(p["character_id"] or "base"): _jsonable(p) for p in after_rows}
        changed = sorted(
            key for key, row in after.items()
            if key in before
            and (before[key].get("preset_id") != row.get("preset_id")
                 or before[key].get("model_family") != row.get("model_family")
                 or int(before[key].get("revision") or 0) != int(row.get("revision") or 0)))
        db.record_audit(conn, actor=actor_of(caller), action="tts.voices.recast",
                        target_type="work", target_id=work_id,
                        before=before, after=after,
                        reason=reason or "admin recast voices for active engine")
    voices = [
        {"character_id": p["character_id"], "name": p.get("canonical_name"),
         "previous_preset_id": (before.get(p["character_id"] or "base") or {}).get("preset_id"),
         "preset_id": p.get("preset_id"), "model_family": p.get("model_family"),
         "revision": int(p.get("revision") or 1), "locked": bool(p.get("locked"))}
        for p in after_rows
    ]
    return {
        "work_id": work_id,
        "engine": engine_id,
        "model_family": model_family,
        "preset_count": len(presets),
        "profiles": len(after_rows),
        "changed": len(changed),
        "voices": sorted(voices, key=lambda v: (v["character_id"] is not None,
                                                (v["name"] or "").casefold())),
        "needs_rerender": True,
        "warning": ("Existing rendered audio is not removed or re-rendered automatically; "
                    "re-render chapters to hear the new voices."),
    }


def set_tts_route(engine: Engine, caller: Caller, task: str, *, provider_id: str,
                  fallback_provider_id: str | None = None) -> dict:
    with engine.begin() as conn:
        before = db.list_tts_routes(conn).get(task)
        row = db.set_tts_route(conn, task, provider_id=provider_id,
                               fallback_provider_id=fallback_provider_id)
        db.record_audit(conn, actor=actor_of(caller), action="tts.route.set",
                        target_type="tts_task", target_id=task,
                        before=_jsonable(before), after=_jsonable(row),
                        reason="admin")
        providers = {p["id"]: p for p in db.list_tts_providers(conn)}
        return {"task": row["task"], "provider_id": row["provider_id"],
                "provider_name": providers.get(row["provider_id"], {}).get("name", "missing"),
                "fallback_provider_id": row.get("fallback_provider_id"),
                "fallback_provider_name":
                    providers.get(row.get("fallback_provider_id") or "", {}).get("name"),
                "updated_at": row["updated_at"]}


# ---------------------------------------------------------------- system status

# Unit names installed by deploy/systemd (see deploy/README.md).
SERVICE_UNITS = ("aab-api", "aab-worker")


def _meminfo() -> dict | None:
    try:
        values: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    swap_total = values.get("SwapTotal", 0)
    return {
        "total_bytes": total,
        "available_bytes": available,
        "used_bytes": max(0, total - available),
        "swap_total_bytes": swap_total,
        "swap_used_bytes": max(0, swap_total - values.get("SwapFree", 0)),
    }


def _rss_bytes(pid: int | None = None) -> int | None:
    try:
        status = Path(f"/proc/{pid or 'self'}/status").read_text()
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return None


def _uptime_seconds() -> float | None:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _cpu_temperature() -> float | None:
    try:
        raw = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip())
    except (OSError, ValueError):
        return None
    return round(raw / 1000, 1)


def _throttled() -> str | None:
    """Raspberry Pi undervoltage/throttling flags, when vcgencmd exists."""
    binary = shutil.which("vcgencmd")
    if not binary:
        return None
    try:
        result = subprocess.run([binary, "get_throttled"], capture_output=True,
                                text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _service_active(name: str) -> bool | None:
    binary = shutil.which("systemctl")
    if not binary:
        return None
    try:
        result = subprocess.run([binary, "is-active", name], capture_output=True,
                                text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() == "active"


def _worker_status(settings: Settings) -> dict:
    """Scrape the local worker metrics endpoint for model/idle state.

    The worker and API share a host in the supported deployment, so a loopback scrape
    is enough; when unreachable the panel simply shows the worker as offline.
    """
    url = f"http://127.0.0.1:{settings.worker_metrics_port}/metrics"
    headers = ({"Authorization": f"Bearer {settings.metrics_token}"}
               if settings.metrics_token else {})
    try:
        with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=1.0) as response:
            text = response.read().decode("utf-8", "replace")
    except Exception:
        return {"online": False, "state": None, "model_loaded": None, "rss_bytes": None}
    values: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        try:
            name, value = line.rsplit(None, 1)
            values[name.split("{", 1)[0]] = float(value)
        except ValueError:
            continue
    states = {0: "cold", 1: "warm", 2: "rendering"}
    return {
        "online": True,
        "state": states.get(int(values.get("aab_worker_state", 0)), "unknown"),
        "model_loaded": bool(values.get("aab_worker_model_loaded", 0)),
        "rss_bytes": int(values.get("aab_worker_rss_bytes", 0)) or None,
    }


def system_status(engine: Engine, settings: Settings) -> dict:
    """Host, storage, service and worker state for the admin panel.

    Best effort by design: Linux-only probes return null elsewhere, so a Docker
    Compose deployment on any OS renders the same payload.
    """
    media_bytes = directory_size(settings.media_dir)
    try:
        disk = shutil.disk_usage(settings.media_dir)
        disk_total, disk_free = disk.total, disk.free
    except OSError:
        disk_total = disk_free = None
    with engine.connect() as conn:
        queue = db.queue_depth(conn)
    return {
        "uptime_seconds": _uptime_seconds(),
        "load_average": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "cpu_count": os.cpu_count(),
        "memory": _meminfo(),
        "storage": {
            "media_bytes": media_bytes,
            "budget_bytes": (int(settings.media_budget_gb * 1024 ** 3)
                             if settings.media_budget_gb > 0 else None),
            "disk_total_bytes": disk_total,
            "disk_free_bytes": disk_free,
        },
        "temperature_c": _cpu_temperature(),
        "throttled": _throttled(),
        "api_rss_bytes": _rss_bytes(),
        "services": [{"name": name, "active": _service_active(name)}
                     for name in SERVICE_UNITS],
        "worker": _worker_status(settings),
        "queue": {key: int(value) for key, value in queue.items()},
    }
