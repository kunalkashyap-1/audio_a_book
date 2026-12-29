"""Lazy TTS <-> local Ollama memory handoff for attribution model calls.

The worker normally keeps an ONNX TTS provider resident; on a 4 GB Pi a local Ollama
model and that provider do not fit together.  This helper releases cached TTS providers
immediately before the first real local-Ollama chat call, tracks which ``(base_url,
model)`` pairs were used, unloads them at session close with Ollama's ``keep_alive: 0``
and ``/api/ps`` polling, verifies the worker RSS and system ``MemAvailable`` thresholds,
and only then lets the caller reload TTS.

Only the narration and v7 dialogue attribution paths wrap their clients in a handoff
session.  Legacy dialogue attribution and non-Ollama providers are untouched, and a
normal/manual Ollama instance is not managed by this module beyond the explicit
unload requests for the local base URL the AAB service actually called.
"""

from __future__ import annotations

import ipaddress
import logging
import urllib.parse
from typing import Any, Callable

log = logging.getLogger("aab.worker.handoff")

_MIB = 1024 * 1024


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    hostname = host.strip().strip("[]").casefold()
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def local_ollama_target(provider: Any) -> tuple[str, str] | None:
    """Return ``(base_url, model)`` only for a local Ollama chat provider."""
    if provider is None:
        return None
    if str(getattr(provider, "id", "") or "").casefold() != "ollama":
        return None
    base_url = str(getattr(provider, "base_url", "") or "").strip()
    model = str(getattr(provider, "model", "") or "").strip()
    if not base_url or not model:
        return None
    parsed = urllib.parse.urlsplit(base_url)
    if not _is_loopback(parsed.hostname):
        return None
    return base_url.rstrip("/"), model


def _read_worker_rss_bytes() -> int:
    try:
        with open("/proc/self/status", encoding="utf-8") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _read_available_bytes() -> int | None:
    try:
        with open("/proc/meminfo", encoding="utf-8") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class HandoffClient:
    """Thin ChatClient proxy that triggers the handoff before any chat method."""

    def __init__(self, client, handoff: "MemoryHandoff"):
        self._client = client
        self._handoff = handoff

    @property
    def provider(self):
        return getattr(self._client, "provider", None)

    @property
    def available(self) -> bool:
        return bool(getattr(self._client, "available", True))

    def _before(self) -> None:
        provider = getattr(self._client, "provider", None)
        if provider is not None:
            self._handoff.before_call(provider)

    def chat(self, *args, **kwargs):
        self._before()
        return self._client.chat(*args, **kwargs)

    def chat_json(self, *args, **kwargs):
        self._before()
        return self._client.chat_json(*args, **kwargs)

    def chat_structured(self, *args, **kwargs):
        self._before()
        return self._client.chat_structured(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


def wrap_client(client, handoff: "MemoryHandoff | None"):
    if client is None or handoff is None:
        return client
    if isinstance(client, HandoffClient):
        return client
    return HandoffClient(client, handoff)


class MemoryHandoff:
    """One narration+v7 attribution session's TTS/Ollama memory coordination."""

    def __init__(self, settings, *,
                 release_providers_fn: Callable[[], int] | None = None,
                 unload_fn: Callable[..., bool] | None = None,
                 rss_fn: Callable[[], int] | None = None,
                 available_fn: Callable[[], int | None] | None = None):
        self.settings = settings
        self.enabled = bool(getattr(settings, "llm_memory_handoff", True))
        if release_providers_fn is None:
            from .common import release_providers as release_providers_fn
        if unload_fn is None:
            from aab_llm.ollama import unload_model as unload_fn
        self._release_providers = release_providers_fn
        self._unload = unload_fn
        self._rss = rss_fn or _read_worker_rss_bytes
        self._available = available_fn or _read_available_bytes
        self._release_attempted = False
        self._released_count = 0
        self._released_tts = False
        self._models: dict[tuple[str, str], None] = {}
        self._closed = False
        self._memory_verified = True
        self.last_rss_bytes: int | None = None
        self.last_available_bytes: int | None = None

    @property
    def released_tts(self) -> bool:
        return self._released_tts

    @property
    def released_count(self) -> int:
        return self._released_count

    @property
    def memory_verified(self) -> bool:
        return self._memory_verified

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def models(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._models)

    def before_call(self, provider: Any) -> bool:
        """Release TTS once, then remember any local Ollama model being called."""
        if not self.enabled or self._closed:
            return False
        target = local_ollama_target(provider)
        if target is None:
            return False
        self._models[target] = None
        if not self._release_attempted:
            self._release_attempted = True
            try:
                self._released_count = int(self._release_providers() or 0)
            except Exception:  # pragma: no cover - defensive; close still runs
                log.warning("failed to release TTS providers for LLM handoff",
                            exc_info=True)
                self._released_count = 0
            self._released_tts = self._released_count > 0
            if self._released_tts:
                log.info("llm handoff: released %d TTS provider(s) before local Ollama",
                         self._released_count)
        return True

    def _memory_safe(self) -> bool:
        max_rss_mb = int(getattr(
            self.settings, "llm_handoff_max_worker_rss_mb", 1024) or 0)
        min_available_mb = int(getattr(
            self.settings, "llm_handoff_min_available_mb", 400) or 0)
        rss = int(self._rss() or 0)
        available = self._available()
        self.last_rss_bytes = rss
        self.last_available_bytes = available
        safe = True
        if max_rss_mb > 0 and rss > max_rss_mb * _MIB:
            log.warning("llm handoff: worker RSS %.0f MB above %d MB limit",
                        rss / _MIB, max_rss_mb)
            safe = False
        if (min_available_mb > 0 and available is not None
                and available < min_available_mb * _MIB):
            log.warning("llm handoff: MemAvailable %.0f MB below %d MB limit",
                        available / _MIB, min_available_mb)
            safe = False
        return safe

    def close(self) -> bool:
        """Unload tracked local Ollama models and verify memory safety.

        Idempotent: repeated calls return the first verification result without issuing
        more unload requests.  Returns True when memory is safe (or no handoff occurred).
        """
        if self._closed:
            return self._memory_verified
        self._closed = True
        if not self.enabled or not self._models:
            self._memory_verified = True
            return True
        timeout = float(getattr(
            self.settings, "llm_handoff_unload_timeout", 120.0) or 120.0)
        try:
            for base_url, model in list(self._models):
                try:
                    unloaded = self._unload(base_url, model, timeout=timeout)
                except Exception as exc:  # pragma: no cover - defensive
                    log.warning("llm handoff: unload %s at %s raised: %s",
                                model, base_url, exc)
                    unloaded = False
                if not unloaded:
                    log.warning("llm handoff: could not confirm unload of %s at %s",
                                model, base_url)
        finally:
            self._memory_verified = self._memory_safe()
        if not self._memory_verified:
            log.warning(
                "llm handoff: memory unsafe after attribution (worker RSS=%s, "
                "MemAvailable=%s); refusing TTS reload",
                self.last_rss_bytes, self.last_available_bytes)
        return self._memory_verified
