"""Operator startup checks.

These run once per process, before the API accepts traffic or the worker claims a job.
They answer the questions that otherwise surface as a confusing 500 minutes later: is the
data directory writable, can this process reach the database, does the secrets master key
match the stored provider keys, and does every LLM task have a route?

Errors are fatal (the process cannot do its job). Warnings are reported but do not stop a
deployment: a missing optional tool or an unconfigured route has a documented safe fallback.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
from aab_core import Settings, secretbox

log = logging.getLogger("aab.ops.preflight")


@dataclass(frozen=True)
class Issue:
    level: str          # "error" | "warning"
    code: str
    message: str


class PreflightError(RuntimeError):
    """A fatal startup check failed."""


def _writable(path: Path) -> tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".preflight-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, ""
    except OSError as exc:
        return False, str(exc)


def check(settings: Settings, *, role: str = "api",
          engine: sa.Engine | None = None) -> list[Issue]:
    """Return every startup issue. Does not touch the network."""
    issues: list[Issue] = []

    for label, path in (("home", settings.home), ("media", settings.media_dir),
                        ("models", settings.models_dir)):
        ok, error = _writable(path)
        if not ok:
            issues.append(Issue(
                "error", f"{label}_unwritable",
                f"{label} directory {path} is not writable: {error}"))

    if settings.jwt_secret and len(settings.jwt_secret) < 32:
        issues.append(Issue(
            "warning", "weak_jwt_secret",
            "AAB_JWT_SECRET is shorter than 32 bytes; use a long random value"))
    if settings.admin_token and len(settings.admin_token) < 16:
        issues.append(Issue(
            "warning", "weak_admin_token",
            "AAB_ADMIN_TOKEN is short; use at least 16 random characters"))
    if settings.metrics_token and len(settings.metrics_token) < 16:
        issues.append(Issue(
            "warning", "weak_metrics_token",
            "AAB_METRICS_TOKEN is short; use at least 16 random characters"))
    if not settings.metrics_token:
        detail = ("the metrics endpoints are unauthenticated"
                  if not settings.admin_token and not settings.jwt_secret
                  else "Prometheus must send an admin credential")
        issues.append(Issue(
            "warning", "metrics_token",
            f"AAB_METRICS_TOKEN is empty; {detail}. Set a scoped scrape token for "
            "production."))

    try:
        secretbox.master_key(settings.home, settings.secrets_key)
        key_path = settings.home / secretbox.KEY_FILE
        if not settings.secrets_key.strip() and key_path.exists():
            mode = key_path.stat().st_mode & 0o777
            if mode & 0o077:
                issues.append(Issue(
                    "warning", "secrets_key_permissions",
                    f"{key_path} is mode {mode:o}; it should be 0600"))
    except Exception as exc:  # pragma: no cover - filesystem dependent
        issues.append(Issue(
            "error", "secrets_key",
            f"cannot prepare the provider-key master key: {exc}"))

    if not shutil.which("ffmpeg"):
        issues.append(Issue(
            "warning", "ffmpeg_missing",
            "ffmpeg not found; M4B export and audio QC will be unavailable"))

    own_engine = engine is None
    if engine is None:
        engine = db.make_engine(settings.database_url)
    try:
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
        except Exception as exc:
            issues.append(Issue("error", "database",
                                f"database is not reachable: {exc}"))
            return issues

        mode = (settings.llm_provider or "").strip().lower()
        if mode not in {"none", "off"}:
            issues.extend(_check_llm(settings, engine))
        return issues
    finally:
        if own_engine:
            engine.dispose()


def _check_llm(settings: Settings, engine: sa.Engine) -> list[Issue]:
    from aab_llm import registry

    issues: list[Issue] = []
    try:
        config = registry.load(engine, settings)
    except Exception as exc:
        return [Issue("warning", "llm_registry",
                      f"cannot read the LLM provider registry: {exc}")]

    for task in db.LLM_TASKS:
        if not config.chain(task):
            detail = ("will fall back to the deterministic path and flag the book"
                      if task == "cast"
                      else "will fall back to the local rules path")
            issues.append(Issue(
                "warning", f"llm_route_{task}",
                f"LLM task {task!r} has no enabled provider; {detail}"))

    for row in config.providers.values():
        if not row.get("enabled") or not row.get("api_key_enc"):
            continue
        try:
            secretbox.decrypt(row["api_key_enc"], home=settings.home,
                              configured=settings.secrets_key)
        except secretbox.SecretError as exc:
            issues.append(Issue(
                "warning", "llm_provider_key",
                f"provider {row.get('name')!r} cannot be decrypted ({exc}); "
                "re-enter its key in Admin → Language models"))
    return issues


def report(issues: list[Issue], *, role: str = "api") -> None:
    """Log every issue and raise on errors so a broken deployment fails fast."""
    for issue in issues:
        if issue.level == "error":
            log.error("preflight %s: %s", issue.code, issue.message)
        else:
            log.warning("preflight %s: %s", issue.code, issue.message)
    errors = [issue for issue in issues if issue.level == "error"]
    if errors:
        raise PreflightError(
            f"{len(errors)} fatal startup check(s) failed for role {role}: "
            + "; ".join(issue.code for issue in errors))
    log.info("preflight ok (role=%s, warnings=%d)", role,
             sum(1 for issue in issues if issue.level == "warning"))


def run(settings: Settings, *, role: str = "api",
        engine: sa.Engine | None = None) -> list[Issue]:
    issues = check(settings, role=role, engine=engine)
    report(issues, role=role)
    return issues
