"""Runtime TTS provider registry — the speech analogue of ``aab_llm.registry``.

Engine choice, execution device and ordered fallback live in the database
(``tts_providers`` + ``tts_routes``), are re-read on every job (no redeploy, no restart),
and fall back to environment configuration when nothing is configured. A missing or
misconfigured provider degrades to the deterministic fake voice rather than failing
renders; explicit operator selections are honoured and reported.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import sqlalchemy as sa

import aab_db as db
from aab_core import Settings

from aab_providers.router import TTSSelection

log = logging.getLogger("aab.tts")

TTS_TASKS = tuple(db.TTS_TASKS)
RENDER_TASK = "render"

DEFAULT_KIND = "kokoro"


@dataclass
class TTSConfig:
    settings: Settings
    providers: dict[str, dict]
    routes: dict[str, dict]
    stamp: str = ""

    def route(self, task: str) -> dict | None:
        return self.routes.get(task)

    def provider(self, provider_id: str | None) -> dict | None:
        return self.providers.get(provider_id or "")

    def kind(self, provider_id: str | None) -> str | None:
        row = self.provider(provider_id)
        return str(row["kind"]) if row and row.get("kind") else None


def load(engine: sa.Engine, settings: Settings) -> TTSConfig:
    """Read the TTS tables, seeding one local provider on first use."""
    with engine.connect() as conn:
        exists = db.tts_providers_exist(conn)
    if not exists:
        try:
            with engine.begin() as conn:
                db.seed_tts_config(conn, kind=_env_kind(settings))
        except Exception:  # a concurrent process may have seeded first
            log.debug("tts provider seed skipped", exc_info=True)
    with engine.connect() as conn:
        providers = {row["id"]: row for row in db.list_tts_providers(conn)}
        routes = db.list_tts_routes(conn)
    stamp = ";".join(
        f"{key}={row.get('kind')}|{row.get('device') or ''}|{row.get('model_dir') or ''}|"
        f"{row.get('total_steps')}|{row.get('enabled')}|{row.get('updated_at')}"
        for key, row in sorted(providers.items()))
    route_stamp = ";".join(
        f"{task}={route.get('provider_id')}|{route.get('fallback_provider_id') or ''}"
        for task, route in sorted(routes.items()))
    return TTSConfig(settings=settings, providers=providers, routes=routes,
                     stamp=f"{stamp}#{route_stamp}")


def _env_kind(settings: Settings) -> str:
    kind = (settings.tts_provider or "auto").strip().lower()
    if kind in {"kokoro", "supertonic3", "supertone", "fake", "auto"}:
        return "supertonic3" if kind == "supertone" else kind
    return "auto"


def selection(engine: sa.Engine, settings: Settings, task: str = RENDER_TASK,
              ) -> TTSSelection | None:
    """Resolve ``task`` to an ordered engine chain; ``None`` keeps environment defaults."""
    try:
        config = load(engine, settings)
    except Exception:  # never let TTS routing block a render
        log.warning("tts registry unavailable; using environment defaults", exc_info=True)
        return None
    route = config.route(task)
    if not route:
        return None

    rows = [config.provider(route.get("provider_id")),
            config.provider(route.get("fallback_provider_id"))]
    rows = [row for row in rows if row and row.get("enabled")]
    if not rows:
        return None

    kinds = tuple(dict.fromkeys(_kind(row) for row in rows))
    first = rows[0]
    models_dir = (str(first.get("model_dir")).strip()
                  if first.get("model_dir") else None)
    total_steps = int(first.get("total_steps") or 8)
    return TTSSelection(
        kind=kinds[0], fallback_kinds=kinds[1:], chain=kinds,
        device=_device(first), models_dir=models_dir, total_steps=total_steps,
        stamp=f"{config.stamp}|{task}")


def _kind(row: dict) -> str:
    kind = str(row.get("kind") or DEFAULT_KIND).strip().lower()
    return "supertonic3" if kind in {"supertonic3", "supertone"} else kind


def _device(row: dict | None) -> str | None:
    if not row:
        return None
    value = (row.get("device") or "").strip().lower()
    return value or None


def current_stamp(engine: sa.Engine, settings: Settings) -> str:
    try:
        return load(engine, settings).stamp
    except Exception:
        return ""
