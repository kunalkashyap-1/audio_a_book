"""Startup preflight: fatal checks fail fast, degraded routes stay warnings."""

from __future__ import annotations

from dataclasses import replace

import aab_db as db
from aab_ops import PreflightError, check, report


def _codes(issues) -> set[str]:
    return {issue.code for issue in issues}


def test_clean_rules_only_instance_has_no_errors(settings, engine):
    issues = check(settings, role="api", engine=engine)
    assert not [issue for issue in issues if issue.level == "error"]
    report(issues, role="api")  # warnings alone must not raise


def test_missing_llm_route_is_a_warning(settings, engine):
    llm = replace(settings, llm_provider="ollama")
    with engine.begin() as conn:
        provider = db.create_llm_provider(
            conn, name="local", kind="ollama", base_url="http://127.0.0.1:11434",
            default_model="lfm3-omni:2b")
        for task in db.LLM_TASKS:
            db.set_llm_route(conn, task, provider_id=provider["id"])
        db.update_llm_provider(conn, provider["id"], {"enabled": False})

    issues = check(llm, role="api", engine=engine)
    codes = _codes(issues)
    assert {f"llm_route_{task}" for task in db.LLM_TASKS} <= codes
    assert not [issue for issue in issues if issue.level == "error"]
    report(issues, role="api")


def test_undecryptable_provider_key_is_reported(settings, engine):
    llm = replace(settings, llm_provider="ollama")
    with engine.begin() as conn:
        provider = db.create_llm_provider(
            conn, name="router", kind="openai_compatible",
            base_url="http://192.168.1.14:11011/v1", default_model="auto",
            api_key_enc="enc:v1:not-a-valid-token")
        for task in db.LLM_TASKS:
            db.set_llm_route(conn, task, provider_id=provider["id"])

    issues = check(llm, role="api", engine=engine)
    assert "llm_provider_key" in _codes(issues)


def test_fatal_issue_raises(settings, engine):
    from aab_ops import Issue

    try:
        report([Issue("error", "database", "gone")], role="worker")
    except PreflightError as exc:
        assert "database" in str(exc)
    else:  # pragma: no cover - assertion helper
        raise AssertionError("report() did not raise on a fatal issue")
