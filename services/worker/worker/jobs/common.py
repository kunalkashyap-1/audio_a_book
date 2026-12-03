"""Shared worker helpers."""

from __future__ import annotations

import sqlalchemy as sa

from aab_core import Settings
from aab_providers import TTSProvider, build_provider
from aab_tts import registry as tts_registry

from .. import killswitch

_cache: dict[tuple, TTSProvider] = {}


class _GuardedProvider:
    """Re-checks the kill switch immediately before every synthesis batch."""

    def __init__(self, provider: TTSProvider, engine: sa.Engine):
        self._provider = provider
        self._engine = engine

    def __getattr__(self, name):
        return getattr(self._provider, name)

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
