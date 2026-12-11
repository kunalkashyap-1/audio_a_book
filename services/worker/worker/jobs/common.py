"""Shared worker helpers."""

from __future__ import annotations

import logging

import sqlalchemy as sa

from aab_core import Settings
from aab_providers import TTSProvider, build_provider
from aab_tts import registry as tts_registry

from .. import killswitch

log = logging.getLogger("aab.worker")

_cache: dict[tuple, TTSProvider] = {}


class _GuardedProvider:
    """Re-checks the kill switch immediately before every synthesis batch."""

    def __init__(self, provider: TTSProvider, engine: sa.Engine):
        self._provider = provider
        self._engine = engine

    def __getattr__(self, name):
        value = getattr(self._provider, name)
        if name == "synthesize_with_meta":
            # The router path reports provenance; it must keep the same kill-switch
            # guarantee as the plain synthesize path (this wrapper is the only guard).
            def guarded(*args, **kwargs):
                killswitch.ensure_allowed(self._engine)
                return value(*args, **kwargs)
            return guarded
        return value

    def synthesize(self, lines, voice):
        killswitch.ensure_allowed(self._engine)
        return self._provider.synthesize(lines, voice)


def get_provider(settings: Settings, engine: sa.Engine | None = None,
                 task: str = tts_registry.RENDER_TASK) -> TTSProvider:
    """Resolve the active TTS provider.

    With an ``engine``, admin-managed TTS configuration in the database wins and is
    re-read for every job (dynamic, no restart); otherwise environment settings apply.
    Built providers are cached on their effective configuration.
    """
    selection = tts_registry.selection(engine, settings, task) if engine is not None else None
    key = _key(settings, selection) + (id(engine),)
    if key not in _cache:
        provider = build_provider(settings, selection)
        _cache[key] = _GuardedProvider(provider, engine) if engine is not None else provider
    return _cache[key]


def _key(settings: Settings, selection) -> tuple:
    if selection is not None:
        return ("selection", selection.stamp, selection.kind, selection.chain,
                selection.device or "", selection.models_dir or "",
                selection.total_steps, str(settings.models_dir))
    return ("env", settings.tts_provider, settings.tts_device,
            settings.kokoro_device, str(settings.models_dir))


def providers_loaded() -> int:
    """How many TTS providers are currently resident in this process."""
    return len(_cache)


def release_providers() -> int:
    """Close and forget every cached TTS provider.

    Used by the idle roll-down on low-memory hosts (a 4 GB Raspberry Pi): ONNX
    sessions hold hundreds of MB long after the job that needed them. Returns how many
    providers were released. The next TTS job rebuilds one transparently.
    """
    released = 0
    for key, provider in list(_cache.items()):
        inner = getattr(provider, "_provider", provider)
        try:
            close = getattr(inner, "close", None)
            if close is not None:
                close()
        except Exception:  # a failing close must not keep the model alive
            log.warning("tts provider close failed", exc_info=True)
        finally:
            _cache.pop(key, None)
            released += 1
    if released:
        import gc

        gc.collect()
        try:  # glibc keeps freed arenas; ask it to return them to the OS.
            import ctypes

            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass  # non-glibc platforms simply reclaim lazily
    return released
