from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import Engine

import aab_db as db
import aab_metrics
from aab_core import Settings, Unauthorized
from services.api.dependencies import (get_caller, get_engine, get_provider,
                                       get_settings)
from services.api.schemas.meta import Health

router = APIRouter(tags=["meta"])


@router.get("/health", response_model=Health)
def health(
    settings: Settings = Depends(get_settings),
    engine: Engine = Depends(get_engine),
    provider=Depends(get_provider),
) -> dict:
    with engine.connect() as conn:
        queue = db.queue_depth(conn)
    return {
        "status": "ok",
        "provider": provider.model_id,
        "provider_version": provider.model_version,
        "speech": provider.id,
        "queue": queue,
        "auth_required": bool(settings.admin_token or settings.jwt_secret),
        "accounts_enabled": bool(settings.jwt_secret),
    }


@router.get("/metrics", response_class=PlainTextResponse)
def metrics_endpoint(
    request: Request,
    settings: Settings = Depends(get_settings),
    engine: Engine = Depends(get_engine),
) -> str:
    """Prometheus exposition format: DB gauges plus process counters.

    Protected on any deployment with credentials: scoped to ``AAB_METRICS_TOKEN`` when set,
    otherwise to an admin caller. An unconfigured single-operator instance stays open so
    local scraping keeps working.
    """
    if settings.metrics_token:
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else ""
        if not supplied:
            supplied = request.headers.get("x-admin-token", "") or \
                request.query_params.get("token", "")
        if not supplied or not hmac.compare_digest(settings.metrics_token, supplied):
            raise Unauthorized("metrics require a valid scrape token")
    elif not get_caller(request).admin:
        raise Unauthorized("metrics require an admin credential")

    aab_metrics.apply_samples(db.metric_samples(settings, engine))
    return aab_metrics.render()
