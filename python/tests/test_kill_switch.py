"""Phase 6 kill switch: one control, three modes, a 5-second provider gate.

The behaviour under test is the operator contract from spec 06-admin §7.3: once the
switch leaves ``normal`` no new TTS/LLM call may start, queued work pauses instead of
failing, and reads/playback keep working.
"""

from __future__ import annotations

import time

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from aab_core import Paused
from aab_jobs import drain
from aab_llm.client import ChatClient
from services.api.app import create_app
from services.worker.worker import killswitch
from services.worker.worker.main import HANDLERS

from test_pipeline import count_renders, render_chapter, seed_book


class _CountingProvider:
    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages, timeout=None, options=None) -> str:
        self.calls += 1
        return "ok"


def _job_for(engine, target_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(
            sa.select(db.jobs).where(db.jobs.c.target_id == target_id)
        ).mappings().one())


def test_kill_switch_api_defaults_validates_and_audits(settings) -> None:
    client = TestClient(create_app(settings))

    assert client.get("/api/v1/admin/kill-switch").json()["mode"] == "normal"

    r = client.put("/api/v1/admin/kill-switch",
                   json={"mode": "cache_only", "reason": "provider incident"})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "cache_only"
    assert client.get("/api/v1/admin/kill-switch").json()["mode"] == "cache_only"

    trail = client.get("/api/v1/admin/audit",
                       params={"action": "kill_switch.set"}).json()["items"]
    assert trail[0]["target_id"] == "kill_switch"
    assert trail[0]["before"] == {"mode": "normal"}
    assert trail[0]["after"] == {"mode": "cache_only"}
    assert trail[0]["reason"] == "provider incident"

    # An unknown mode is rejected before it reaches the database.
    assert client.put("/api/v1/admin/kill-switch",
                      json={"mode": "off"}).status_code == 422

    assert client.put("/api/v1/admin/kill-switch",
                      json={"mode": "normal"}).status_code == 200
    assert client.get("/api/v1/admin/kill-switch").json()["mode"] == "normal"


def test_engaged_switch_pauses_renders_then_resumes(engine, settings, sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]

    with engine.begin() as conn:
        db.set_kill_switch(conn, "cache_only")
    killswitch.reset()

    render_set_id = render_chapter(engine, settings, chapter)
    started = time.monotonic()
    drained = drain(engine, settings.worker_id, HANDLERS, settings)
    assert time.monotonic() - started < 5

    # The job was requeued, not failed, and no provider work happened.
    assert drained == 1  # one claim, requeued, then drain stops
    assert _job_for(engine, render_set_id)["state"] == "queued"
    assert count_renders(engine) == 0

    # Every guarded call observes the brake immediately (well inside the 5 s gate).
    with pytest.raises(Paused):
        killswitch.ensure_allowed(engine)

    # The API read path is unaffected: catalogue and book pages still work.
    client = TestClient(create_app(settings))
    assert client.get("/api/v1/books").status_code == 200

    with engine.begin() as conn:
        db.set_kill_switch(conn, "normal")
    killswitch.reset()
    drain(engine, settings.worker_id, HANDLERS, settings)
    assert count_renders(engine) > 0
    assert _job_for(engine, render_set_id)["state"] == "succeeded"


def test_hard_stop_also_blocks_provider_calls(engine, settings) -> None:
    with engine.begin() as conn:
        db.set_kill_switch(conn, "hard_stop")
    killswitch.reset()
    with pytest.raises(Paused):
        killswitch.ensure_allowed(engine)
    with engine.begin() as conn:
        db.set_kill_switch(conn, "normal")
    killswitch.reset()


def test_guarded_provider_checks_kill_switch_on_meta_path(engine) -> None:
    """The provenance-reporting path is a synthesis call and must stay guarded."""
    from aab_providers import TTSLine, Voice
    from aab_providers.fake import FakeProvider
    from aab_providers.router import ProviderRouter
    from services.worker.worker.jobs.common import _GuardedProvider

    guarded = _GuardedProvider(ProviderRouter([FakeProvider()]), engine)
    lines = [TTSLine(line_id="l1", text="Hello.")]
    voice = Voice(preset_id="base_warm")
    assert guarded.synthesize_with_meta(lines, voice).parts
    # A provider without the optional method still reports absence, not AttributeError.
    assert getattr(_GuardedProvider(FakeProvider(), engine),
                   "synthesize_with_meta", None) is None

    with engine.begin() as conn:
        db.set_kill_switch(conn, "cache_only")
    killswitch.reset()
    try:
        with pytest.raises(Paused):
            guarded.synthesize_with_meta(lines, voice)
    finally:
        with engine.begin() as conn:
            db.set_kill_switch(conn, "normal")
        killswitch.reset()


def test_llm_client_guard_blocks_chat(engine) -> None:
    fake = _CountingProvider()
    client = ChatClient(fake, guard=killswitch.guard(engine))

    assert client.chat("hello") == "ok"
    assert fake.calls == 1

    with engine.begin() as conn:
        db.set_kill_switch(conn, "cache_only")
    killswitch.reset()
    with pytest.raises(Paused):
        client.chat("hello")
    assert fake.calls == 1

    with engine.begin() as conn:
        db.set_kill_switch(conn, "normal")
    killswitch.reset()
    assert client.chat("hello") == "ok"
    assert fake.calls == 2
