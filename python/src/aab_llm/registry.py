"""Runtime LLM routing: which provider/model serves each task.

Providers and task routes live in the database so an operator can add, disable or replace
them from the admin plane without a redeploy. Stored API keys are Fernet ciphertext and are
decrypted only when a client is built for a job.

A task never silently falls back to a different provider unless the admin configured one:
that is what turned a capable router into a 2 B local model and produced a bad cast.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import sqlalchemy as sa

import aab_db as db
from aab_core import Settings, secretbox

from .client import ChatClient
from .llama_server import LlamaServerProvider
from .ollama import OllamaProvider
from .provider import LLMProvider

log = logging.getLogger("aab.llm.registry")

# Availability probes are cheap but not free; a job resolves each task at most once.
_PROBE_TTL = 30.0
_PROBE_CACHE: dict[tuple[str, str], tuple[float, bool, str]] = {}

# The worker sets this once per job. It keeps per-user routing out of every function
# signature while still making the resolution explicit at the job boundary.
_REQUEST_USER: ContextVar[str | None] = ContextVar("aab_llm_request_user", default=None)
_UNSET = object()


@contextmanager
def request_user(user_id: str | None):
    token = _REQUEST_USER.set(user_id)
    try:
        yield
    finally:
        _REQUEST_USER.reset(token)


@dataclass
class RoutedClient:
    """A live client plus the provider row that built it (needed for context limits)."""
    client: ChatClient
    task: str
    provider_id: str
    model: str
    row: dict


@dataclass
class LLMConfig:
    settings: Settings
    providers: dict[str, dict]
    routes: dict[str, dict]
    stamp: str = ""
    guard: object | None = None

    def route(self, task: str) -> dict | None:
        return self.routes.get(task)

    def chain(self, task: str) -> list[tuple[dict, str]]:
        """Primary, then an explicitly configured fallback. Empty when unconfigured."""
        route = self.routes.get(task)
        if not route:
            return []
        out: list[tuple[dict, str]] = []
        for provider_id, model in (
                (route.get("provider_id"), route.get("model")),
                (route.get("fallback_provider_id"), None)):
            if not provider_id:
                continue
            row = self.providers.get(provider_id)
            if not row or not row.get("enabled"):
                continue
            out.append((row, model or row.get("default_model") or ""))
        return out

    def client(self, task: str) -> ChatClient | None:
        for row, model in self.chain(task):
            if self.guard is not None:
                self.guard()
            provider = build_provider(row, self.settings, model)
            if provider is None:
                continue
            ok, error = probe(provider)
            if ok:
                log.info("llm.route task=%s provider=%s model=%s",
                         task, row.get("name"), model)
                return ChatClient(provider, guard=self.guard)
            log.warning("llm.route task=%s provider=%s unavailable (%s)",
                        task, row.get("name"), error or "unreachable")
        if not self.chain(task):
            log.warning("llm.route task=%s has no usable provider", task)
        return None


def probe(provider: LLMProvider) -> tuple[bool, str]:
    key = (getattr(provider, "base_url", ""), getattr(provider, "model", ""))
    now = time.monotonic()
    cached = _PROBE_CACHE.get(key)
    if cached and now - cached[0] < _PROBE_TTL:
        return cached[1], cached[2]
    if hasattr(provider, "probe"):
        ok, error = provider.probe()
    else:
        ok = provider.is_available()
        error = "" if ok else "unreachable"
    _PROBE_CACHE[key] = (now, ok, error)
    return ok, error


def build_provider(row: dict, settings: Settings, model: str) -> LLMProvider | None:
    """Instantiate the adapter for one provider row, decrypting its key only here."""
    try:
        api_key = secretbox.decrypt(row.get("api_key_enc") or "", home=settings.home,
                                    configured=settings.secrets_key)
    except secretbox.SecretError as exc:
        log.error("llm.provider %s: %s", row.get("name"), exc)
        return None
    timeout = float(row.get("timeout_s") or 90.0)
    max_tokens = int(row.get("max_tokens") or 1200)
    kind = str(row.get("kind") or "openai_compatible").lower()
    if kind == "ollama":
        return OllamaProvider(settings, base_url=row.get("base_url"),
                              model=model, timeout=timeout)
    if kind in {"openai_compatible", "llama_server", "openai", "router"}:
        capabilities = row.get("capabilities") or {}
        return LlamaServerProvider(settings, base_url=row.get("base_url"), model=model,
                                   api_key=api_key, timeout=timeout,
                                   max_tokens=max_tokens,
                                   reasoning_off=capabilities.get("reasoning_off"))
    log.error("llm.provider %s: unsupported kind %r", row.get("name"), kind)
    return None


def _user_provider(conn, user_id: str) -> tuple[dict | None, str]:
    """The caller's private provider row plus its configuration stamp.

    The private row is intentionally flattened into the same shape as an admin provider
    so ``LLMConfig.chain`` and every client builder work unchanged.
    """
    row = db.get_user_llm_config(conn, user_id)
    if not row or not row.get("enabled"):
        return None, ""
    provider = {
        "id": f"user:{user_id}",
        "name": f"private:{user_id}",
        "kind": row["kind"],
        "base_url": row["base_url"],
        "default_model": row["model"],
        "api_key_enc": row.get("api_key_enc"),
        "capabilities": row.get("capabilities") or {},
        "timeout_s": row.get("timeout_s") or 90,
        "max_tokens": row.get("max_tokens") or 1200,
        "context_window": row.get("context_window"),
        "enabled": bool(row.get("enabled", True)),
        "updated_at": row.get("updated_at"),
    }
    return provider, str(row.get("updated_at") or "")


def load(engine: sa.Engine, settings: Settings, guard=None,
         user_id: str | None = _UNSET) -> LLMConfig:
    """Read the route table and merge in a caller's private provider, if any.

    Resolution rules:
    - a user's own provider serves every task for that user's jobs;
    - otherwise the shared admin configuration is used while sharing is enabled;
    - admins and operator jobs always use the shared configuration;
    - sharing disabled with no private provider leaves the user with no LLM route.
    """
    if user_id is _UNSET:
        user_id = _REQUEST_USER.get()
    with engine.connect() as conn:
        exists = db.llm_providers_exist(conn)
    if not exists:
        try:
            with engine.begin() as conn:
                db.seed_llm_config(conn, ollama_base_url=settings.ollama_base_url,
                                   default_model=settings.llm_model)
        except Exception:  # a concurrent process may have seeded it first
            log.debug("LLM provider seed skipped", exc_info=True)
    with engine.connect() as conn:
        providers = {row["id"]: row for row in db.list_llm_providers(conn)}
        routes = db.list_llm_routes(conn)
        stamp = db.llm_config_stamp(conn)
        shared = db.llm_shared_access(conn)
        private = None
        private_stamp = ""
        is_admin = False
        if user_id:
            try:
                user = db.get_user(conn, user_id)
                is_admin = user.get("role") == "admin"
            except Exception:
                user = None
            if user and not is_admin:
                private, private_stamp = _user_provider(conn, user_id)
    if private is not None:
        providers[private["id"]] = private
        now = private.get("updated_at") or ""
        routes = {
            task: {
                "task": task, "provider_id": private["id"], "model": None,
                "fallback_provider_id": None, "updated_at": now,
            }
            for task in db.LLM_TASKS
        }
        stamp = f"{stamp}|private:{user_id}:{private_stamp}"
    elif user_id and not is_admin and not shared:
        # The administrator has opted out of shared access and this account has not
        # supplied a provider. No task may fall back to the admin's route.
        routes = {}
        stamp = f"{stamp}|shared:off:{user_id}"
    return LLMConfig(settings=settings, providers=providers, routes=routes, stamp=stamp,
                     guard=guard)


def open_task(engine: sa.Engine, settings: Settings, task: str,
              guard=None) -> RoutedClient | None:
    """Resolve a task to a live client and the provider row/model that will serve it."""
    config = load(engine, settings, guard=guard)
    for row, model in config.chain(task):
        if guard is not None:
            guard()
        provider = build_provider(row, settings, model)
        if provider is None:
            continue
        ok, error = probe(provider)
        if ok:
            log.info("llm.route task=%s provider=%s model=%s",
                     task, row.get("name"), model)
            return RoutedClient(ChatClient(provider, guard=guard), task, row["id"],
                                model, row)
        log.warning("llm.route task=%s provider=%s unavailable (%s)",
                    task, row.get("name"), error or "unreachable")
    if not config.chain(task):
        log.warning("llm.route task=%s has no usable provider", task)
    return None


def client_for(engine: sa.Engine, settings: Settings, task: str,
               guard=None) -> ChatClient | None:
    routed = open_task(engine, settings, task, guard=guard)
    return routed.client if routed else None
