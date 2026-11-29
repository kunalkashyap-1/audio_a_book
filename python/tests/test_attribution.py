"""Chapter-level LLM attribution: windowing, parsing, caching and fallbacks."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

import aab_db as db
from aab_llm import attribution
from aab_llm.attribution import Line, build_cast, pack_windows, parse_assignments
from aab_llm.context import resolve_context_window
from aab_llm.provider import LLMError, LLMTruncated
from services.worker.worker.jobs import tts as tts_job


class FakeClient:
    available = True

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []
        self.provider = SimpleNamespace(context_window=lambda: None)

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        if not self.responses:
            raise AssertionError("unexpected extra attribution call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ShrinkingClient(FakeClient):
    """Refuse prompts above ``max_lines`` so the pass has to split the window."""

    def __init__(self, max_lines: int):
        super().__init__()
        self.max_lines = max_lines
        self.assigned: list[int] = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        user = messages[-1]["content"]
        block = user.split("ASSIGN:\n", 1)[1].split("\n\n", 1)[0]
        numbers = [int(row.split("|", 1)[0]) for row in block.splitlines() if row]
        if len(numbers) > self.max_lines:
            raise LLMTruncated("window too large")
        self.assigned.extend(numbers)
        return {"a": [[number, 1] for number in numbers]}


def _lines(count: int) -> list[Line]:
    return [Line(ordinal=index, kind="narration", text=f"I read line number {index}.",
                 segment_id=f"sg_{index}") for index in range(count)]


def _cast() -> list[attribution.CastEntry]:
    return build_cast([
        {"id": "ch_addie", "canonical_name": "Addie", "aliases": ["Addie Reilly"]},
        {"id": "ch_jay", "canonical_name": "Jay", "aliases": []},
    ])


class _TruncatingProvider:
    def __init__(self):
        self.calls = 0

    def chat(self, messages, timeout=None, options=None):
        self.calls += 1
        raise LLMTruncated("cut off")


def test_attribution_does_not_pay_for_token_growth_retries() -> None:
    from aab_llm.client import ChatClient

    provider = _TruncatingProvider()
    with pytest.raises(LLMTruncated):
        ChatClient(provider).chat_json(
            [{"role": "user", "content": "x"}], retries=1,
            options={"max_tokens": 100}, token_growth=False)
    assert provider.calls == 1

    # The default behaviour for ingest stays unchanged: grow the output budget twice.
    provider = _TruncatingProvider()
    with pytest.raises(LLMTruncated):
        ChatClient(provider).chat_json(
            [{"role": "user", "content": "x"}], options={"max_tokens": 100})
    assert provider.calls == 3


# Windowing ---------------------------------------------------------------

def test_windows_respect_the_context_budget() -> None:
    lines = _lines(40)
    windows = pack_windows(lines, context_tokens=400, overhead=100)
    assert len(windows) > 1
    assert [line for window in windows for line in window] == lines
    assert all(window for window in windows)


def test_minimum_window_floor_still_covers_every_line() -> None:
    lines = _lines(3)
    windows = pack_windows(lines, context_tokens=1, overhead=10_000)
    assert [line for window in windows for line in window] == lines


def test_windows_respect_the_output_budget() -> None:
    """A huge context window must not ask for more pairs than the reply can hold."""
    lines = _lines(146)
    windows = pack_windows(lines, context_tokens=200_000, overhead=0, output_tokens=1200)
    assert len(windows) == 2
    per_window = (1200 - 64) // attribution.TOKENS_PER_LINE
    assert all(len(window) <= per_window for window in windows)
    assert [line for window in windows for line in window] == lines


def test_empty_reply_for_narration_is_not_split() -> None:
    """A narration-only window the model leaves empty is already base voice."""
    segments = [
        {"id": f"sg_{index}", "ordinal": index, "kind": "narration",
         "text": f"The room was quiet number {index}."}
        for index in range(10)
    ]
    client = FakeClient({"a": []})
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=1200, chapter={"title": "One"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}])
    assert len(client.calls) == 1
    assert outcome.status == "complete"
    assert set(outcome.assignments.values()) == {None}


def test_empty_reply_for_dialogue_stops_after_one_split() -> None:
    segments = [
        {"id": f"sg_{index}", "ordinal": index, "kind": "dialogue",
         "text": f'"Line {index}," she said.'}
        for index in range(8)
    ]
    client = FakeClient(*[{"a": []} for _ in range(20)])
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=1200, chapter={"title": "One"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}])
    assert len(client.calls) <= 6
    assert outcome.status == "failed"
    assert outcome.unresolved == {f"sg_{index}" for index in range(8)}


# Parsing -----------------------------------------------------------------

def test_compact_pairs_are_parsed() -> None:
    window = _lines(3)
    parsed, problems = parse_assignments({"a": [[1, 1], [2, 0], [3, 2]]}, window, _cast())
    assert parsed == {1: 1, 2: 0, 3: 2}
    assert problems == []


def test_named_assignments_are_accepted() -> None:
    window = _lines(3)
    parsed, problems = parse_assignments({
        "assignments": [
            {"line": 1, "speaker": "Addie Reilly"},
            {"line": 2, "speaker": "base"},
            {"line": 3, "speaker": "Jay"},
        ]
    }, window, _cast())
    assert parsed == {1: 1, 2: 0, 3: 2}
    assert problems == []


def test_bad_assignments_are_reported_not_applied() -> None:
    window = _lines(3)
    parsed, problems = parse_assignments({"a": [
        [1, 99],            # cast index out of range
        [9, 1],             # line not in this window
        [2, "Nobody"],      # invented name
        ["x", 1],           # bad line number
        "nonsense",         # unreadable
    ]}, window, _cast())
    assert parsed == {}
    assert len(problems) == 5

    parsed, problems = parse_assignments("not json at all", window, _cast())
    assert parsed == {}
    assert problems


def test_third_person_narration_keeps_the_base_voice() -> None:
    window = [
        Line(ordinal=0, kind="narration", text="She said nothing.", segment_id="sg_0"),
        Line(ordinal=1, kind="narration", text="I said nothing.", segment_id="sg_1"),
    ]
    parsed, problems = parse_assignments(
        {"a": [[1, 1], [2, 2]]}, window,
        build_cast([{"id": "ch_addie", "canonical_name": "Addie", "aliases": []},
                    {"id": "ch_jay", "canonical_name": "Jay", "aliases": []}]),
        strict_narration=True)
    assert parsed == {2: 2}
    assert problems == []


# Orchestration -----------------------------------------------------------

def test_truncated_windows_shrink_until_they_fit() -> None:
    segments = [
        {"id": f"sg_{index}", "ordinal": index, "kind": "narration",
         "text": f"I counted sentence {index} of the chapter."}
        for index in range(20)
    ]
    client = ShrinkingClient(max_lines=3)
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=900, output_tokens=400, chapter={"title": "One"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}],
        max_calls=40)
    assert outcome.status == "complete"
    assert outcome.unresolved == set()
    assert set(outcome.assignments.values()) == {"ch_addie"}
    assert sorted(int(key.split("_")[1]) for key in outcome.assignments) == list(range(20))
    assert len(client.calls) > 1


def test_protected_and_heading_lines_never_reach_the_model() -> None:
    segments = [
        {"id": "sg_0", "ordinal": 0, "kind": "heading", "text": "Chapter Two"},
        {"id": "sg_1", "ordinal": 1, "kind": "dialogue", "text": '"Wait," Jay said.'},
        {"id": "sg_2", "ordinal": 2, "kind": "narration",
         "text": "I knew the room was cold."},
    ]
    client = FakeClient({"a": [[3, 1]]})
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=400, chapter={"title": "Two"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}],
        protected={"sg_1"})
    prompt = client.calls[0][-1]["content"]
    assert "Chapter Two" not in prompt
    assert "Wait" not in prompt
    assert outcome.assignments == {"sg_2": "ch_addie"}
    assert outcome.unresolved == set()


def test_third_person_chapter_never_voices_narration_as_a_character() -> None:
    segments = [
        {"id": "sg_0", "ordinal": 0, "kind": "narration", "text": "She said nothing."},
        {"id": "sg_1", "ordinal": 1, "kind": "dialogue", "text": '"Wait," Jay said.'},
    ]
    client = FakeClient({"a": [[1, 1], [2, 1]]})
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=400, chapter={"title": "Two"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}])
    assert outcome.assignments == {"sg_1": "ch_addie"}


def test_explicit_base_clears_a_previous_guess() -> None:
    segments = [
        {"id": "sg_0", "ordinal": 0, "kind": "dialogue", "text": '"Wait," Jay said.',
         "character_id": "ch_jay"}
    ]
    client = FakeClient({"a": [[1, 0]]})
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=400, chapter={"title": "Two"},
        segments=segments, characters=[
            {"id": "ch_jay", "canonical_name": "Jay", "aliases": []}])
    assert outcome.assignments == {"sg_0": None}


def test_verbose_shape_is_used_when_the_compact_one_fails() -> None:
    segments = [
        {"id": f"sg_{index}", "ordinal": index, "kind": "narration",
         "text": f"I read line {index}."}
        for index in range(2)
    ]
    client = FakeClient(
        {"unexpected": True},
        {"assignments": [{"line": 1, "speaker": "Addie"},
                         {"line": 2, "speaker": "Addie"}]},
    )
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=400, chapter={"title": "Two"},
        segments=segments, characters=[
            {"id": "ch_addie", "canonical_name": "Addie", "aliases": []}])
    assert outcome.status == "complete"
    assert set(outcome.assignments.values()) == {"ch_addie"}
    assert len(client.calls) == 2


def test_failed_calls_leave_every_line_unresolved() -> None:
    segments = [
        {"id": "sg_0", "ordinal": 0, "kind": "dialogue", "text": '"Wait," Jay said.'}
    ]
    client = FakeClient(LLMError("down"), LLMError("down"))
    outcome = attribution.attribute_chapter(
        client=client, context_tokens=4096, output_tokens=400, chapter={"title": "Two"},
        segments=segments, characters=[
            {"id": "ch_jay", "canonical_name": "Jay", "aliases": []}])
    assert outcome.status == "failed"
    assert outcome.assignments == {}
    assert outcome.unresolved == {"sg_0"}


# Context resolution ------------------------------------------------------

class Provider:
    def __init__(self, value):
        self.value = value

    def context_window(self):
        return self.value


def test_context_override_wins(settings) -> None:
    row = {"id": "lp_override", "context_window": 12_345, "default_model": "qwen2.5"}
    assert resolve_context_window(row, Provider(99_999), settings) == (12_345, "config")


def test_provider_discovery_beats_the_registry(settings) -> None:
    row = {"id": "lp_discover", "context_window": None, "default_model": "qwen2.5"}
    assert resolve_context_window(row, Provider(8_192), settings) == (8_192, "provider")


def test_registry_hint_then_configured_fallback(settings) -> None:
    qwen = {"id": "lp_qwen", "context_window": None, "default_model": "qwen2.5"}
    assert resolve_context_window(qwen, Provider(None), settings) == (32_768, "model")

    unknown = {"id": "lp_unknown", "context_window": None, "default_model": "mystery"}
    tokens, source = resolve_context_window(unknown, Provider(None), settings)
    assert source == "fallback"
    assert tokens == settings.attribution_context_tokens


# TTS integration ---------------------------------------------------------

def _seed_chapter(engine) -> dict:
    with engine.begin() as conn:
        work = db.create_work(conn, title="Book", author=None, language="en",
                              rights_basis="public_domain_us")
        revision = db.create_revision(conn, work_id=work["id"], source_path="unused.txt",
                                      language="en")
        chapter = db.insert_chapters(conn, revision["id"], [
            {"title": "One", "text": "I, Addie, knew the truth. The room was cold."}])[0]
        rows = db.insert_characters(conn, work["id"], [
            {"name": "Addie", "aliases": ["Addie Reilly"]}, {"name": "Jay"}])
        db.insert_blocks(conn, chapter["id"], [{"kind": "narration", "text": "unused"}])
        db.insert_segments(conn, revision["id"], chapter["id"], [
            {"kind": "narration", "text": "I, Addie, knew the truth.", "phon": "I",
             "speaker_kind": "unattributed", "attribution_source": "none"},
            {"kind": "narration", "text": "The room was cold.", "phon": "room",
             "speaker_kind": "unattributed", "attribution_source": "none"},
            {"kind": "dialogue", "text": '"Wait," Jay said.', "phon": "wait",
             "speaker_kind": "character", "character_id": rows[1]["id"],
             "attribution_source": "heuristic"},
            {"kind": "heading", "text": "Chapter Two", "phon": "chapter",
             "speaker_kind": "unattributed", "attribution_source": "none"},
        ])
        db.ensure_voices(conn, work["id"], "fake", ["base", "voice_a", "voice_b"])
        return {"work": work, "chapter": chapter, "addie": rows[0], "jay": rows[1]}


def _routed(client, *, context_window=None) -> SimpleNamespace:
    return SimpleNamespace(
        client=client, task="attribution", provider_id="lp_test", model="test-model",
        row={"id": "lp_test", "max_tokens": 1200, "context_window": context_window,
             "default_model": "test-model"})


def _online_settings(settings):
    return replace(settings, llm_provider="ollama", llm_attribution="auto")


def test_attribution_is_cached_and_applied(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    settings = _online_settings(settings)
    client = FakeClient({"a": [[1, 1], [2, 0], [3, 2]]})
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(client))
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: None)

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        cached = db.get_chapter_attribution(conn, seeded["chapter"]["id"])
    by_ordinal = {row["ordinal"]: row for row in rows}
    assert by_ordinal[0]["character_id"] == seeded["addie"]["id"]
    assert by_ordinal[0]["attribution_source"] == "llm"
    assert by_ordinal[1]["character_id"] is None
    assert by_ordinal[1]["attribution_source"] == "none"
    assert by_ordinal[2]["character_id"] == seeded["jay"]["id"]
    assert cached["status"] == "complete"
    assert cached["segments_attributed"] == 3

    # A second render reads the cache and never probes or calls the model.
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: pytest.fail("cache was not reused"))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])


def test_partial_attribution_is_cached_too(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    settings = _online_settings(settings)
    client = FakeClient({"a": [[1, 1]]})  # the other two lines stay unresolved
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(client))
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: None)

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])
    with engine.connect() as conn:
        cached = db.get_chapter_attribution(conn, seeded["chapter"]["id"])
    assert cached["status"] == "partial"

    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: pytest.fail("partial result was not cached"))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])


def test_manual_corrections_are_protected(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    settings = _online_settings(settings)
    with engine.begin() as conn:
        dialogue = next(row for row in db.chapter_segments(
            conn, seeded["chapter"]["id"]) if row["kind"] == "dialogue")
        db.record_dialogue_correction(
            conn, work_id=seeded["work"]["id"], segment_text_hash=dialogue["text_hash"],
            speaker_name="Addie", reason="test")

    client = FakeClient({"a": [[1, 1], [2, 0], [3, 2]]})
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(client))
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: None)

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    dialogue = next(row for row in rows if row["kind"] == "dialogue")
    assert dialogue["character_id"] == seeded["addie"]["id"]
    prompt = client.calls[0][-1]["content"]
    assert "Wait" not in prompt


def test_off_mode_never_calls_the_model(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    settings = replace(settings, llm_attribution="off")
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: pytest.fail("off mode called the model"))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])


def test_required_mode_fails_loudly_when_the_route_is_down(engine, settings,
                                                            monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    settings = replace(settings, llm_provider="ollama", llm_attribution="required")
    monkeypatch.setattr(tts_job.llm_registry, "open_task", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="route is unavailable"):
        tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    settings = replace(settings, llm_provider="none")
    with pytest.raises(RuntimeError, match="disabled"):
        tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])


def test_existing_installs_gain_the_attribution_route(engine) -> None:
    with engine.begin() as conn:
        provider = db.create_llm_provider(
            conn, name="local", kind="ollama", base_url="http://127.0.0.1:11434",
            default_model="lfm3-omni:2b")
        db.set_llm_route(conn, "cast", provider_id=provider["id"], model="auto")
    db.init_db(engine)
    with engine.connect() as conn:
        routes = db.list_llm_routes(conn)
    assert routes["attribution"]["provider_id"] == routes["cast"]["provider_id"]
    assert routes["attribution"]["model"] == "auto"


def test_chapter_title_prefixes_the_first_line_for_attribution() -> None:
    from aab_llm.attribution import _render_window, _cast_block
    lines = [
        Line(ordinal=0, kind="narration", text="The room was quiet.", segment_id="sg_0"),
        Line(ordinal=1, kind="dialogue", text='"Hello," Jay said.', segment_id="sg_1"),
    ]
    rendered = _render_window(lines[:1], lines, [], {"title": "Chapter Two"})
    assert "CHAPTER TITLE: Chapter Two" in rendered
    assert "[CHAPTER TITLE: Chapter Two] The room was quiet." in rendered
    # only the first line of the chapter is prefixed
    rendered_all = _render_window(lines, lines, [], {"title": "Chapter Two"})
    assert rendered_all.count("[CHAPTER TITLE") == 1
    assert '[CHAPTER TITLE: Chapter Two] \"Hello,\" Jay said.' not in rendered_all
