"""Account-scoped use cases: own books, own narration provider, onboarding."""

from __future__ import annotations

import ipaddress
import socket
import time
from urllib.parse import urlparse

from sqlalchemy import Engine

import aab_db as db
from aab_core import InvalidInput, NotFound, Settings, secretbox
from aab_llm import registry as llm_registry
from services.api.services import quota as quota_service


# ---------------------------------------------------------------- books

def _my_book(row: dict, conn, *, active_model: str | None = None,
             user_id: str | None = None) -> dict:
    work_id = row["id"]
    profiles = db.list_voice_profiles(conn, work_id)
    voice_models = sorted({profile["model_family"] for profile in profiles
                           if profile.get("model_family")})
    voices = sorted({profile.get("canonical_name") or "Base voice"
                     for profile in profiles})
    engine_mismatch = bool(active_model and voice_models
                           and active_model not in voice_models)
    revision = db.latest_revision(conn, work_id)
    narration_rows = (db.list_chapter_narration_voices(conn, revision["id"])
                      if revision else [])
    modes = sorted({row["mode"] for row in narration_rows if row.get("mode")})
    characters = sorted({row["canonical_name"] for row in narration_rows
                         if row.get("canonical_name")})
    states = {row["state"] for row in narration_rows if row.get("state")}
    overrides = (db.list_user_narration_overrides(conn, user_id, work_id)
                 if user_id else {})
    return {
        "id": row["id"], "title": row["title"], "author": row["author"],
        "language": row["language"], "status": row["status"],
        "chapters": int(row.get("chapters") or 0),
        "rights_basis": row["rights_basis"],
        "series_id": row.get("series_id"),
        "series_title": row.get("series_title"),
        "series_position": row.get("series_position"),
        "created_at": row["created_at"],
        "deleted_at": row.get("deleted_at"),
        "voices": voices,
        "voice_model_family": voice_models[0] if voice_models else None,
        "active_model_family": active_model,
        "engine_mismatch": engine_mismatch,
        "narration_mode": (modes[0] if len(modes) == 1 else "mixed" if modes else None),
        "narration_character": characters[0] if len(characters) == 1 else None,
        "narration_warning": bool(states & {"unresolved", "error"}),
        "user_narration_overrides": len(overrides),
    }


def my_books(engine: Engine, user_id: str, *,
             active_model: str | None = None) -> dict:
    with engine.connect() as conn:
        rows = db.list_owned_works(conn, user_id)
        items = [_my_book(row, conn, active_model=active_model, user_id=user_id)
                 for row in rows]
    return {"items": items, "total": len(items)}


def set_narration_voice(engine: Engine, user_id: str, book_id: str,
                        chapter_ordinal: int,
                        character_id: str | None) -> dict:
    """Set or clear this account's narration voice for one chapter.

    The choice is per account: clearing it reveals the operator's global override (or
    the automatic narration decision) again.
    """
    with engine.begin() as conn:
        work = db.get_work(conn, book_id)
        if work.get("owner_id") != user_id:
            raise NotFound("book not found")
        revision = db.latest_revision(conn, book_id)
        chapter = (db.get_chapter_by_ordinal(conn, revision["id"], chapter_ordinal)
                   if revision else None)
        if chapter is None:
            raise NotFound("chapter not found")
        if character_id:
            cast = {row["id"] for row in db.list_characters(conn, book_id)}
            if character_id not in cast:
                raise InvalidInput("Choose a voice from this book.")
            db.set_user_narration_override(
                conn, user_id, book_id, chapter_ordinal, character_id)
        else:
            db.clear_user_narration_override(conn, user_id, book_id, chapter_ordinal)
        db.record_audit(
            conn, actor=f"user:{user_id}", action="narration.user_override",
            target_type="chapter", target_id=chapter["id"],
            after={"character_id": character_id},
            reason="account narration voice")
        override = db.get_user_narration_override(
            conn, user_id, book_id, chapter_ordinal)
        global_override = db.get_narration_override(conn, book_id, chapter_ordinal)
    return {
        "book_id": book_id,
        "chapter_ordinal": chapter_ordinal,
        "character_id": override["character_id"] if override else None,
        "source": ("user" if override else
                   "global" if global_override else None),
    }


# ---------------------------------------------------------------- narration provider

def _key_hint(row: dict, settings: Settings) -> str | None:
    if not row.get("api_key_enc"):
        return None
    try:
        key = secretbox.decrypt(row["api_key_enc"], home=settings.home,
                                configured=settings.secrets_key)
    except secretbox.SecretError:
        return "unreadable"
    return f"…{key[-4:]}" if len(key) >= 4 else "set"


def _config_info(row: dict, settings: Settings) -> dict:
    return {
        "kind": row["kind"], "base_url": row["base_url"], "model": row["model"],
        "has_key": bool(row.get("api_key_enc")),
        "key_hint": _key_hint(row, settings),
        "timeout_s": float(row["timeout_s"]), "max_tokens": int(row["max_tokens"]),
        "context_window": row.get("context_window"),
        "enabled": bool(row.get("enabled", True)),
        "updated_at": row.get("updated_at"),
    }


def shared_model_name(conn) -> str | None:
    """Name of the model accounts inherit, never its address or credential."""
    providers = {row["id"]: row for row in db.list_llm_providers(conn)}
    routes = db.list_llm_routes(conn)
    for task in ("chapters", "cast", "vision", "attribution"):
        route = routes.get(task)
        if not route:
            continue
        provider = providers.get(route["provider_id"])
        if not provider or not provider.get("enabled"):
            continue
        model = route.get("model") or provider.get("default_model")
        name = provider.get("name") or "Shared"
        return f"{name} · {model}" if model else name
    return None


def llm_status(engine: Engine, settings: Settings, user_id: str, *,
               admin: bool = False) -> dict:
    with engine.connect() as conn:
        shared = db.llm_shared_access(conn)
        row = db.get_user_llm_config(conn, user_id)
        shared_model = shared_model_name(conn) if shared else None
        quota_status = quota_service.status(conn, user_id, admin=admin)
    configured = bool(row and row.get("enabled"))
    return {
        "shared_access": shared,
        "shared_model": shared_model,
        "configured": configured,
        "config": _config_info(row, settings) if row else None,
        "can_prepare": configured or (shared and shared_model is not None),
        "quota": quota_status,
    }


def _normalise_base_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise InvalidInput("Enter an http:// or https:// address for your model.")
    if parsed.username or parsed.password:
        raise InvalidInput("The address must not contain a username or password.")
    return url


def _assert_public_endpoint(url: str, settings: Settings) -> None:
    """Reject endpoints that would make the server reach its own private network.

    Self-hosted models on a LAN are a legitimate setup, so an operator can opt out with
    ``AAB_LLM_ALLOW_PRIVATE_URLS``. The default protects accounts from being used to scan
    the host's internal network.
    """
    if settings.llm_allow_private_urls:
        return
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise InvalidInput("Enter a valid address for your model.")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise InvalidInput("Use a public address for your model, not this server.")
    try:
        infos = socket.getaddrinfo(host, parsed.port or 80,
                                   type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise InvalidInput("We couldn't look up that address. Check it and try again.") from None
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:  # pragma: no cover - getaddrinfo returns valid literals
            continue
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_multicast or address.is_unspecified):
            raise InvalidInput(
                "Use a public address for your model, not a private or local one.")


def save_llm_config(engine: Engine, settings: Settings, user_id: str, *,
                    kind: str, base_url: str, model: str, api_key: str | None,
                    timeout_s: float, max_tokens: int,
                    context_window: int | None, admin: bool = False) -> dict:
    if kind not in {"ollama", "openai_compatible"}:
        raise InvalidInput("Choose a supported provider type.")
    url = _normalise_base_url(base_url)
    _assert_public_endpoint(url, settings)
    if not model.strip():
        raise InvalidInput("Enter the model name your provider serves.")
    with engine.begin() as conn:
        existing = db.get_user_llm_config(conn, user_id) or {}
        if api_key is None:
            encrypted = existing.get("api_key_enc")
        elif api_key.strip():
            encrypted = secretbox.encrypt(api_key.strip(), home=settings.home,
                                          configured=settings.secrets_key)
        else:
            encrypted = None
        db.upsert_user_llm_config(
            conn, user_id, kind=kind, base_url=url, model=model.strip(),
            api_key_enc=encrypted, timeout_s=timeout_s, max_tokens=max_tokens,
            context_window=context_window, enabled=True)
    return llm_status(engine, settings, user_id, admin=admin)


def delete_llm_config(engine: Engine, settings: Settings, user_id: str, *,
                      admin: bool = False) -> dict:
    with engine.begin() as conn:
        db.delete_user_llm_config(conn, user_id)
    return llm_status(engine, settings, user_id, admin=admin)


def probe_user_config(engine: Engine, settings: Settings, user_id: str) -> dict:
    with engine.connect() as conn:
        row = db.get_user_llm_config(conn, user_id)
    if not row:
        raise NotFound("You have not added a provider yet.")
    _assert_public_endpoint(row["base_url"], settings)
    provider_row = {
        "name": f"private:{user_id}", "kind": row["kind"],
        "base_url": row["base_url"], "default_model": row["model"],
        "api_key_enc": row.get("api_key_enc"),
        "capabilities": row.get("capabilities") or {},
        "timeout_s": row.get("timeout_s") or 90,
        "max_tokens": row.get("max_tokens") or 1200,
    }
    provider = llm_registry.build_provider(provider_row, settings, row["model"])
    if provider is None:
        return {"ok": False, "error": "The stored key could not be read.",
                "latency_ms": None}
    started = time.monotonic()
    ok, error = provider.probe() if hasattr(provider, "probe") else (
        provider.is_available(), "")
    return {
        "ok": bool(ok),
        "error": None if ok else _friendly_probe_error(error),
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def _friendly_probe_error(error: str | None) -> str:
    reason = (error or "").lower()
    if "auth" in reason or "401" in reason or "403" in reason:
        return "The provider rejected the API key."
    if "not found" in reason or "404" in reason:
        return "The address answered, but the model was not found."
    if "timeout" in reason:
        return "The provider did not answer in time."
    return "We couldn't reach that provider. Check the address and model."
