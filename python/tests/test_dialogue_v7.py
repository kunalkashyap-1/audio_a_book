"""v7 dialogue attribution, Pi-fit provider options and service-scoped memory handoff."""

from __future__ import annotations

import io
import json
import urllib.request
from dataclasses import replace
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

import aab_db as db
from aab_core import Settings
from aab_llm import dialogue_v7
from aab_llm.client import ChatClient
from aab_llm.llama_server import LlamaServerProvider
from aab_llm.ollama import (OllamaProvider, _normal_model_names, running_models,
                            unload_model)
from services.worker.worker.jobs import ingest as ingest_job
from services.worker.worker.jobs import tts as tts_job
from services.worker.worker.jobs.memory_handoff import (HandoffClient, MemoryHandoff,
                                                         local_ollama_target,
                                                         wrap_client)


# ---------------------------------------------------------------- fixtures/helpers


def _cast() -> list[dict]:
    return [
        {"id": "ch_addie", "canonical_name": "Addie", "aliases": ["Addie Reilly"],
         "role": "protagonist", "persona": {"gender_presentation": "f"}},
        {"id": "ch_jay", "canonical_name": "Jay", "aliases": ["Jayden"],
         "role": "friend", "persona": {"gender_presentation": "m"}},
        {"id": "ch_sam", "canonical_name": "Sam", "aliases": [],
         "role": "neighbor", "persona": {"gender_presentation": "unknown"}},
        {"id": "ch_rhea", "canonical_name": "Rhea", "aliases": [],
         "role": "sister", "persona": {"gender_presentation": "f"}},
    ]


def _seg(ordinal: int, kind: str, text: str, *, unit: int | None = None,
         paragraph: int | None = None, fallback: str | None = None,
         character_id: str | None = None, source: str = "heuristic",
         segment_id: str | None = None) -> dict:
    return {
        "id": segment_id or f"sg_{ordinal}",
        "ordinal": ordinal,
        "kind": kind,
        "text": text,
        "text_hash": f"hash-{ordinal}",
        "character_id": character_id,
        "fallback_character_id": fallback,
        "source_unit_ordinal": ordinal if unit is None else unit,
        "paragraph_ordinal": ordinal if paragraph is None else paragraph,
        "attribution_source": source,
    }


class V7Client:
    available = True

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[list[dict], dict]] = []
        self.provider = SimpleNamespace(context_window=lambda: None)

    def chat_structured(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if not self.answers:
            raise AssertionError("unexpected v7 chat_structured call")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class NarrationClient:
    available = True

    def __init__(self, *answers, events: list[str] | None = None):
        self.answers = list(answers)
        self.calls: list[list[dict]] = []
        self.events = events if events is not None else []
        self.provider = SimpleNamespace(context_window=lambda: None)

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        self.events.append("narration")
        if not self.answers:
            raise AssertionError("unexpected narration call")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class LegacyClient:
    available = True

    def __init__(self, *answers, events: list[str] | None = None):
        self.answers = list(answers)
        self.calls: list[list[dict]] = []
        self.events = events if events is not None else []
        self.provider = SimpleNamespace(context_window=lambda: None)

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        self.events.append("legacy")
        if not self.answers:
            raise AssertionError("unexpected legacy call")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _voice(name: str, evidence: list[str]) -> dict:
    return {"mode": "first_person", "pov_character": name,
            "evidence": evidence, "confidence": 0.92}


def _routed(client) -> SimpleNamespace:
    return SimpleNamespace(
        client=client, task="attribution", provider_id="lp_test",
        model="qwen3.5:4b-UD-Q3_K_XL",
        row={"id": "lp_test", "max_tokens": 1200, "context_window": None,
             "default_model": "qwen3.5:4b-UD-Q3_K_XL"})


def _seed_v7_chapter(engine) -> dict:
    with engine.begin() as conn:
        work = db.create_work(conn, title="V7 Book", author=None, language="en",
                              rights_basis="public_domain_us")
        revision = db.create_revision(conn, work_id=work["id"],
                                      source_path="unused.txt", language="en")
        chapter = db.insert_chapters(conn, revision["id"], [
            {"title": "One", "text": "I, Addie, studied Jay."}])[0]
        rows = db.insert_characters(conn, work["id"], [
            {"name": row["canonical_name"], "aliases": row["aliases"],
             "role": row["role"], "persona": row["persona"]}
            for row in _cast()
        ])
        by_name = {row["name"]: row for row in rows}
        db.insert_blocks(conn, chapter["id"], [
            {"kind": "narration", "text": "I, Addie, studied Jay."}])
        db.insert_segments(conn, revision["id"], chapter["id"], [
            {"kind": "narration", "text": "I, Addie, studied Jay.", "phon": "I",
             "speaker_kind": "unattributed", "attribution_source": "none",
             "source_unit_ordinal": 0, "paragraph_ordinal": 0},
            {"kind": "dialogue", "text": "Wait,", "phon": "wait",
             "speaker_kind": "character", "character_id": by_name["Jay"]["id"],
             "fallback_character_id": by_name["Jay"]["id"],
             "attribution_source": "heuristic",
             "source_unit_ordinal": 1, "paragraph_ordinal": 1},
            {"kind": "narration", "text": "Jay said.", "phon": "jay",
             "speaker_kind": "unattributed", "attribution_source": "none",
             "source_unit_ordinal": 2, "paragraph_ordinal": 1},
            {"kind": "narration", "text": "Addie looked away.", "phon": "addie",
             "speaker_kind": "unattributed", "attribution_source": "none",
             "source_unit_ordinal": 3, "paragraph_ordinal": 2},
            {"kind": "dialogue", "text": "Don't.", "phon": "don't",
             "speaker_kind": "character", "character_id": by_name["Jay"]["id"],
             "fallback_character_id": by_name["Jay"]["id"],
             "attribution_source": "heuristic",
             "source_unit_ordinal": 4, "paragraph_ordinal": 3},
            {"kind": "narration", "text": "The room went quiet.", "phon": "room",
             "speaker_kind": "unattributed", "attribution_source": "none",
             "source_unit_ordinal": 5, "paragraph_ordinal": 3},
        ])
        db.ensure_voices(conn, work["id"], "fake", ["base", "voice_a", "voice_b"])
        segments = db.chapter_segments(conn, chapter["id"])
        return {"work": work, "chapter": chapter, "revision": revision,
                "characters": rows, "by_name": by_name, "segments": segments}


# ---------------------------------------------------------------- settings/db/ingest


def test_settings_parse_v7_and_handoff_env(settings, monkeypatch) -> None:
    assert settings.dialogue_attribution_engine == "legacy"
    assert settings.llm_memory_handoff is True
    assert settings.dialogue_v7_num_ctx == 2048
    monkeypatch.setenv("AAB_DIALOGUE_ATTRIBUTION_ENGINE", "v7-shadow")
    monkeypatch.setenv("AAB_DIALOGUE_ATTRIBUTION_V7_WORK_IDS", "bk_1, bk_2")
    monkeypatch.setenv("AAB_DIALOGUE_V7_FORMAT", "json")
    monkeypatch.setenv("AAB_DIALOGUE_V7_THINK", "yes")
    monkeypatch.setenv("AAB_DIALOGUE_V7_MAX_CALLS", "7")
    monkeypatch.setenv("AAB_LLM_MEMORY_HANDOFF", "off")
    monkeypatch.setenv("AAB_LLM_HANDOFF_MIN_AVAILABLE_MB", "512")
    loaded = Settings.load()
    assert loaded.dialogue_attribution_engine == "v7-shadow"
    assert loaded.dialogue_attribution_v7_work_ids == "bk_1, bk_2"
    assert loaded.dialogue_v7_format == "json"
    assert loaded.dialogue_v7_think is True
    assert loaded.dialogue_v7_max_calls == 7
    assert loaded.llm_memory_handoff is False
    assert loaded.llm_handoff_min_available_mb == 512


def test_segment_metadata_is_stored_and_only_new_columns_backfill(engine) -> None:
    seeded = _seed_v7_chapter(engine)
    jay = seeded["by_name"]["Jay"]["id"]
    addie = seeded["by_name"]["Addie"]["id"]
    with engine.connect() as conn:
        row = next(item for item in db.chapter_segments(conn, seeded["chapter"]["id"])
                   if item["kind"] == "dialogue")
    assert row["source_unit_ordinal"] == 1
    assert row["paragraph_ordinal"] == 1
    assert row["fallback_character_id"] == jay

    # Simulate an attributed row: a later startup must not rebaseline its fallback.
    with engine.begin() as conn:
        conn.execute(sa.update(db.narration_segments)
                     .where(db.narration_segments.c.id == row["id"])
                     .values(character_id=addie))
    db._migrate_v7_segment_metadata(engine, [])
    with engine.connect() as conn:
        again = next(item for item in db.chapter_segments(conn, seeded["chapter"]["id"])
                     if item["id"] == row["id"])
    assert again["fallback_character_id"] == jay
    assert again["character_id"] == addie

    # Newly added columns backfill from ordinal/current character.
    with engine.begin() as conn:
        conn.execute(sa.update(db.narration_segments)
                     .where(db.narration_segments.c.id == row["id"])
                     .values(source_unit_ordinal=None, paragraph_ordinal=None,
                             fallback_character_id=None))
    db._migrate_v7_segment_metadata(
        engine, [("narration_segments", "source_unit_ordinal"),
                 ("narration_segments", "paragraph_ordinal"),
                 ("narration_segments", "fallback_character_id")])
    with engine.connect() as conn:
        migrated = next(item for item in db.chapter_segments(conn, seeded["chapter"]["id"])
                        if item["id"] == row["id"])
    assert migrated["source_unit_ordinal"] == migrated["ordinal"]
    assert migrated["paragraph_ordinal"] == migrated["ordinal"]
    assert migrated["fallback_character_id"] == addie


def test_v7_hashes_cover_metadata_and_cast_persona() -> None:
    base = [{"id": "ch_a", "canonical_name": "Addie", "aliases": ["A"],
             "role": "lead", "persona": {"gender_presentation": "f"}}]
    changed_gender = [{"id": "ch_a", "canonical_name": "Addie", "aliases": ["A"],
                       "role": "lead", "persona": {"gender_presentation": "m"}}]
    changed_role = [{"id": "ch_a", "canonical_name": "Addie", "aliases": ["A"],
                     "role": "villain", "persona": {"gender_presentation": "f"}}]
    assert db.dialogue_v7_cast_hash(base) != db.dialogue_v7_cast_hash(changed_gender)
    assert db.dialogue_v7_cast_hash(base) != db.dialogue_v7_cast_hash(changed_role)
    assert db.dialogue_v7_context_hash(pov_name="Addie", title="One") != \
        db.dialogue_v7_context_hash(pov_name="Jay", title="One")
    assert db.dialogue_v7_config_hash({"batch": 12}) != \
        db.dialogue_v7_config_hash({"batch": 10})


def test_ingest_segments_keep_grouping_and_fallback_across_tts_chunks() -> None:
    from aab_story import Unit

    long_text = "Word " * 30
    units = [
        Unit(kind="narration", text="Before.", speaker=None, confidence=0.0,
             method="test", paragraph=0),
        Unit(kind="dialogue", text=long_text.strip(), speaker="Jay",
             confidence=1.0, method="test", paragraph=1),
        Unit(kind="narration", text="After.", speaker=None, confidence=0.0,
             method="test", paragraph=1),
    ]
    rows = ingest_job._segments(units, {"jay": "ch_jay"}, max_chars=30, language="en")
    dialogue = [row for row in rows if row["kind"] == "dialogue"]
    assert len(dialogue) > 1
    assert {row["source_unit_ordinal"] for row in dialogue} == {1}
    assert {row["paragraph_ordinal"] for row in dialogue} == {1}
    assert {row["fallback_character_id"] for row in dialogue} == {"ch_jay"}
    after = next(row for row in rows if row["text"] == "After.")
    assert after["source_unit_ordinal"] == 2
    assert after["fallback_character_id"] is None


def test_reset_dialogue_attribution_preserves_manual_rows(engine) -> None:
    seeded = _seed_v7_chapter(engine)
    jay = seeded["by_name"]["Jay"]["id"]
    addie = seeded["by_name"]["Addie"]["id"]
    dialogue = [row for row in seeded["segments"] if row["kind"] == "dialogue"]
    with engine.begin() as conn:
        db.apply_attribution(conn, seeded["chapter"]["id"],
                             {dialogue[0]["id"]: addie}, source="manual")
        db.apply_attribution(conn, seeded["chapter"]["id"],
                             {dialogue[1]["id"]: addie}, source="llm")
        reset = db.reset_dialogue_attribution(conn, seeded["chapter"]["id"])
    with engine.connect() as conn:
        rows = {row["id"]: row for row in
                db.chapter_segments(conn, seeded["chapter"]["id"])}
    assert rows[dialogue[0]["id"]]["character_id"] == addie
    assert rows[dialogue[0]["id"]]["attribution_source"] == "manual"
    assert rows[dialogue[1]["id"]]["character_id"] == jay
    assert rows[dialogue[1]["id"]]["attribution_source"] == "heuristic"
    assert reset == 1


# ---------------------------------------------------------------- structured output


def test_chat_structured_capability_gated_and_filters_generic_options() -> None:
    class PlainProvider:
        id = "openai_compatible"

        def __init__(self):
            self.calls = []

        def chat(self, messages, timeout=None, options=None):
            self.calls.append({"messages": messages, "timeout": timeout,
                               "options": options})
            return '```json\n{"Q1": "Addie"}\n```'

    provider = PlainProvider()
    client = ChatClient(provider)
    parsed = client.chat_structured(
        [{"role": "user", "content": "hi"}], schema={"type": "object"},
        format="schema", options={"temperature": 0, "seed": 42,
                                  "max_tokens": 100, "num_ctx": 2048,
                                  "num_thread": 4, "num_predict": None},
        think=False)
    assert parsed == {"Q1": "Addie"}
    call = provider.calls[0]
    assert call["options"] == {"temperature": 0, "seed": 42, "max_tokens": 100}
    assert "response_format" not in call["options"]
    assert "num_ctx" not in call["options"]
    assert "think" not in call

    assert not hasattr(LlamaServerProvider, "chat_structured")

    class StructuredProvider:
        id = "ollama"

        def __init__(self):
            self.calls = []

        def chat(self, messages, timeout=None, options=None):
            raise AssertionError("structured provider must use chat_structured")

        def chat_structured(self, messages, *, schema=None, format=None, timeout=None,
                            options=None, think=None):
            self.calls.append({"schema": schema, "format": format, "timeout": timeout,
                               "options": options, "think": think})
            return '{"Q1": "Unknown"}'

    structured = StructuredProvider()
    assert ChatClient(structured).chat_structured(
        "hi", schema={"type": "object"}, format="schema",
        options={"num_ctx": 2048}, think=False) == {"Q1": "Unknown"}
    assert structured.calls[0]["schema"] == {"type": "object"}
    assert structured.calls[0]["think"] is False


def test_ollama_structured_payload_options_and_unload_helpers(settings, monkeypatch) -> None:
    captured = []

    def fake_post(self, payload, timeout=None):
        captured.append(payload)
        return '{"Q1": "Addie"}'

    provider = OllamaProvider(settings, base_url="http://127.0.0.1:11435",
                              model="qwen3.5:4b-UD-Q3_K_XL")
    monkeypatch.setattr(provider, "_post_chat", fake_post.__get__(provider))
    schema = {"type": "object", "properties": {"Q1": {"type": "string"}},
              "required": ["Q1"]}
    assert provider.chat_structured(
        [{"role": "user", "content": "x"}], schema=schema, format="schema",
        options={"num_ctx": 2048, "num_thread": 4, "temperature": 0, "seed": 42,
                 "num_predict": 80}, think=False) == '{"Q1": "Addie"}'
    assert captured[0]["format"] == schema
    assert captured[0]["think"] is False
    assert captured[0]["options"]["num_ctx"] == 2048

    provider.chat_structured([{"role": "user", "content": "x"}], format="json")
    assert captured[1]["format"] == "json"
    assert "think" not in captured[1]
    provider.chat_structured([{"role": "user", "content": "x"}], format="prompt")
    assert "format" not in captured[2]

    # Unload helper normalizes /v1 and /api bases, POSTs keep_alive=0, polls /api/ps.
    urls = []
    loaded = {"qwen3.5:4b-UD-Q3_K_XL:latest"}

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(self.payload).encode()

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        urls.append(url)
        if url.endswith("/api/generate"):
            body = json.loads(req.data.decode())
            assert body == {"model": "qwen3.5:4b-UD-Q3_K_XL", "keep_alive": 0}
            loaded.clear()
            return Response({"done": True})
        if url.endswith("/api/ps"):
            return Response({"models": [{"name": name} for name in loaded]})
        raise AssertionError(url)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert unload_model("http://127.0.0.1:11435/v1", "qwen3.5:4b-UD-Q3_K_XL",
                        timeout=1.0, poll_interval=0.01) is True
    assert urls[0] == "http://127.0.0.1:11435/api/generate"
    assert "http://127.0.0.1:11435/api/ps" in urls
    assert running_models("http://127.0.0.1:11435") == set()
    assert _normal_model_names("qwen3.5:4b-UD-Q3_K_XL") == {
        "qwen3.5:4b-UD-Q3_K_XL"}
    assert _normal_model_names("llama3") == {"llama3", "llama3:latest"}

    def unreachable(*args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(urllib.request, "urlopen", unreachable)
    assert running_models("http://127.0.0.1:11435") is None
    assert unload_model("http://127.0.0.1:11435", "model", timeout=0.01) is False


# ---------------------------------------------------------------- v7 deterministic rules


def _plan(segments, *, pov=None, protected=None, characters=None):
    return dialogue_v7.build_chapter_plan(
        segments, characters or _cast(), protected=protected, pov_name=pov)


def test_v7_forced_name_pov_self_id_and_negative_evidence() -> None:
    # Name tag after the quote is deterministic.
    plan = _plan([
        _seg(0, "dialogue", "Hello,", unit=0, paragraph=0, fallback="ch_jay"),
        _seg(1, "narration", "Jay said.", unit=1, paragraph=0, source="none"),
    ])
    assert plan.meta[0]["forced"] is True
    assert plan.meta[0]["forced_name"] == "Jay"
    assert plan.meta[0]["forced_reason"] == "name_tag"
    assert plan.meta[0]["options"] == ["Jay"]

    # "I said" maps to the authoritative POV.
    plan = _plan([
        _seg(0, "dialogue", "I know.", unit=0, paragraph=0, fallback="ch_addie"),
        _seg(1, "narration", "I said.", unit=1, paragraph=0, source="none"),
    ], pov="Addie")
    assert plan.meta[0]["forced"] is True
    assert plan.meta[0]["forced_name"] == "Addie"
    assert plan.meta[0]["forced_reason"] == "pov_tag"

    # Self-identification keeps the name available but never forces it.
    plan = _plan([
        _seg(0, "narration", "Addie looked at Jay.", unit=0, paragraph=0,
             source="none"),
        _seg(1, "dialogue", "I am Addie.", unit=1, paragraph=1, fallback="ch_jay"),
    ], pov="Addie")
    meta = plan.meta[0]
    assert meta["forced"] is False
    assert "Addie" in meta["self_ids"]
    assert "Addie" in meta["options"]

    # A name addressed inside a quote is negative evidence, not a speaker cue.
    plan = _plan([
        _seg(0, "narration", "Addie looked at Jay.", unit=0, paragraph=0,
             source="none"),
        _seg(1, "dialogue", "Addie, wait!", unit=1, paragraph=1, fallback="ch_jay"),
        _seg(2, "narration", "The room was silent.", unit=2, paragraph=1,
             source="none"),
    ], pov="Addie")
    assert "Addie" in plan.meta[0]["banned"]
    assert "Addie" not in plan.meta[0]["options"]
    assert "Jay" in plan.meta[0]["options"]
    assert "Unknown" in plan.meta[0]["options"]


def test_v7_third_person_gender_narrowing_keeps_unknown_gender() -> None:
    plan = _plan([
        _seg(0, "narration", "Jay, Sam, and Rhea waited.", unit=0, paragraph=0,
             source="none"),
        _seg(1, "dialogue", "Wait.", unit=1, paragraph=1, fallback="ch_jay"),
        _seg(2, "narration", "he said.", unit=2, paragraph=1, source="none"),
    ], pov="Addie")
    opts = plan.meta[0]["options"]
    assert plan.meta[0]["cue"]["type"] == "third_male"
    assert "Jay" in opts          # matching male
    assert "Sam" in opts          # unknown gender stays compatible
    assert "Rhea" not in opts     # known female removed
    assert "Addie" not in opts    # POV removed for third-person cue
    assert "Unknown" in opts


def test_v7_scene_cuts_grouping_batches_and_prompt_scope() -> None:
    gap = "Narration between scenes. " * 120
    segments = [
        _seg(0, "narration", "Jay waited.", unit=0, paragraph=0, source="none"),
        _seg(1, "dialogue", "One.", unit=1, paragraph=1, fallback="ch_jay"),
        _seg(2, "narration", gap, unit=2, paragraph=2, source="none"),
        _seg(3, "dialogue", "Two.", unit=3, paragraph=3, fallback="ch_jay"),
    ]
    plan = _plan(segments, pov="Addie", characters=[
        {"id": "ch_addie", "canonical_name": "Addie", "aliases": ["Addie Reilly"],
         "persona": {"gender_presentation": "f"}, "role": "lead"},
        {"id": "ch_jay", "canonical_name": "Jay", "aliases": ["Jayden"],
         "persona": {"gender_presentation": "m"}, "role": "friend"},
    ])
    assert len(plan.scene_cuts) == 1
    assert plan.quote_scene == [0, 1]
    batches = dialogue_v7.make_batches(plan, k=12, max_span=100000)
    assert batches == [[0], [1]]
    messages, choices, _passage = dialogue_v7.build_messages(plan, [0], margin=220)
    user = messages[-1]["content"]
    assert "POV/NARRATOR: Addie" in user
    assert "Jay (m; called Jayden)" in user
    assert set(choices["Q1"]) <= {"Addie", "Jay", "Unknown"}
    assert "allowed choices" in user.lower()

    # Chunks split from one source unit share a quote group and one assignment.
    chunks = [
        _seg(0, "dialogue", "Wait a", unit=4, paragraph=4, fallback="ch_jay",
             segment_id="sg_a"),
        _seg(1, "dialogue", "moment.", unit=4, paragraph=4, fallback="ch_jay",
             segment_id="sg_b"),
    ]
    outcome = dialogue_v7.run_chapter(
        client=V7Client({"Q1": "Unknown"}), segments=chunks,
        characters=_cast(), format_mode="prompt")
    # The first chunk starts with a bare-name-ish quote? Force no model dependence by
    # checking the reconstructed group when no deterministic tag matched.
    plan = _plan(chunks)
    assert len(plan.groups) == 1
    assert plan.groups[0].segment_ids == ["sg_a", "sg_b"]
    assert plan.groups[0].text == "Wait a moment."


def test_v7_unknown_vs_unresolved_and_tolerant_parsing() -> None:
    segments = [
        _seg(0, "narration", "The room was quiet.", unit=0, paragraph=0, source="none"),
        _seg(1, "dialogue", "Mystery.", unit=1, paragraph=1, fallback="ch_jay"),
    ]
    unknown = dialogue_v7.run_chapter(
        client=V7Client({"Q1": "unknown"}), segments=segments, characters=_cast())
    assert unknown.status == "complete"
    assert unknown.assignments == {"sg_1": None}
    assert unknown.proposals[0]["status"] == "unknown"
    assert unknown.proposals[0]["proposed_character_id"] is None

    # Missing/invalid stays unresolved and does not default to Unknown.
    missing = dialogue_v7.run_chapter(
        client=V7Client({"Q2": "Nobody"}), segments=segments, characters=_cast())
    assert missing.status == "failed"
    assert missing.assignments == {}
    assert missing.proposals[0]["status"] == "unresolved"
    assert "Q1=<missing>" in missing.invalid

    assert dialogue_v7.parse_payload("<think>no</think>```json\n{\"Q1\":\"Jay\"}\n```") == {
        "Q1": "Jay"}
    assert dialogue_v7.parse_payload('prefix {"Q1": "Addie"}') == {"Q1": "Addie"}
    cast = dialogue_v7.build_cast_index(_cast())
    accepted, invalid, _raw = dialogue_v7.parse_answers(
        {"q1": "addie reilly"}, {"Q1": ["Addie", "Unknown"]}, cast)
    assert accepted == {"Q1": "Addie"}
    assert invalid == []


def test_v7_protected_groups_excluded_prompt_and_capped_batches_partial() -> None:
    segments = [
        _seg(0, "narration", "The room was quiet.", unit=0, paragraph=0, source="none"),
        _seg(1, "dialogue", "Manual line.", unit=1, paragraph=1, fallback="ch_jay"),
        _seg(2, "narration", "They waited.", unit=2, paragraph=2, source="none"),
        _seg(3, "dialogue", "First target.", unit=3, paragraph=3, fallback="ch_jay"),
        _seg(4, "narration", "Silence.", unit=4, paragraph=4, source="none"),
        _seg(5, "dialogue", "Second target.", unit=5, paragraph=5, fallback="ch_jay"),
    ]
    client = V7Client({"Q1": "Jay"})
    outcome = dialogue_v7.run_chapter(
        client=client, segments=segments, characters=_cast(),
        protected={"sg_1"}, batch=1, margin=0, max_span=100000, max_calls=1)
    prompt = client.calls[0][0][-1]["content"]
    assert "Manual line." not in prompt
    assert "First target." in prompt
    assert "Second target." not in prompt
    assert outcome.status == "partial"
    assert "stopped at max_calls=1" in outcome.error
    assert outcome.assignments == {"sg_3": "ch_jay"}
    statuses = {item["quote_index"]: item["status"] for item in outcome.proposals}
    assert statuses[0] == "manual"
    assert statuses[1] == "resolved"
    assert statuses[2] == "unresolved"
    assert outcome.groups_total == 3
    assert outcome.groups_answered == 1

    # Capped with zero accepted answers is still partial (not an uncached hard failure).
    capped = dialogue_v7.run_chapter(
        client=V7Client({}), segments=segments, characters=_cast(),
        protected={"sg_1"}, batch=1, margin=0, max_span=100000, max_calls=1)
    assert capped.status == "partial"
    assert "stopped at max_calls=1" in capped.error


# ---------------------------------------------------------------- TTS integration


def test_active_v7_runs_narration_first_applies_and_caches(engine, settings,
                                                          monkeypatch) -> None:
    seeded = _seed_v7_chapter(engine)
    settings = replace(settings, llm_provider="ollama", llm_attribution="auto",
                       llm_pov_attribution="auto",
                       dialogue_attribution_engine="v7")
    events: list[str] = []
    narration = NarrationClient(_voice("Addie", ["I, Addie, studied Jay."]),
                                events=events)
    v7 = V7Client({"Q1": "Addie"})
    original = v7.chat_structured

    def timed_structured(messages, **kwargs):
        events.append("v7")
        return original(messages, **kwargs)

    v7.chat_structured = timed_structured  # type: ignore[method-assign]
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: narration)
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(v7))

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    assert events == ["narration", "v7"]
    assert "POV/NARRATOR: Addie" in v7.calls[0][0][-1]["content"]
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        v7_cached = db.get_dialogue_attribution_v7(conn, seeded["chapter"]["id"])
        legacy_cached = db.get_chapter_attribution(conn, seeded["chapter"]["id"])
        proposals = db.list_dialogue_attribution_proposals_v7(
            conn, seeded["chapter"]["id"])
        narration_row = db.get_chapter_narration_voice(
            conn, seeded["chapter"]["id"])
    dialogue = [row for row in rows if row["kind"] == "dialogue"]
    assert dialogue[0]["character_id"] == seeded["by_name"]["Jay"]["id"]
    assert dialogue[1]["character_id"] == seeded["by_name"]["Addie"]["id"]
    assert v7_cached["status"] == "complete"
    assert bool(v7_cached["applied"]) is True
    assert legacy_cached is None
    assert [item["status"] for item in proposals] == ["forced", "resolved"]
    assert narration_row["state"] == "bound"
    assert narration_row["character_id"] == seeded["by_name"]["Addie"]["id"]

    # Second render reuses both narration and active v7 caches without probing.
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: pytest.fail("cache was not reused"))
    monkeypatch.setattr(tts_job, "_cast_client",
                        lambda *args: pytest.fail("narration cache was not reused"))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    # A legacy apply marks the v7 cache unapplied (live rows are now legacy).
    with engine.begin() as conn:
        db.save_chapter_attribution(
            conn, seeded["chapter"]["id"], content_hash="c", cast_hash="x",
            prompt_version="legacy", route_stamp="r", status="complete",
            segments_total=len(rows))
    with engine.connect() as conn:
        assert bool(db.get_dialogue_attribution_v7(
            conn, seeded["chapter"]["id"])["applied"]) is False

    # A fresh v7 pass that fails must not leave that stale row behind as cacheable.
    with engine.begin() as conn:
        db.delete_chapter_attribution(conn, seeded["chapter"]["id"])
        # Remove the deterministic name tag so every dialogue group needs the model.
        conn.execute(sa.update(db.narration_segments)
                     .where(db.narration_segments.c.chapter_id == seeded["chapter"]["id"],
                            db.narration_segments.c.text == "Jay said.")
                     .values(text="The room went quiet."))
    with engine.connect() as conn:
        assert db.get_dialogue_attribution_v7(
            conn, seeded["chapter"]["id"]) is not None
    failing = V7Client(RuntimeError("model down"))
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(failing))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])
    with engine.connect() as conn:
        assert db.get_dialogue_attribution_v7(
            conn, seeded["chapter"]["id"]) is None


def test_v7_shadow_keeps_legacy_live_rows_and_cache(engine, settings, monkeypatch) -> None:
    seeded = _seed_v7_chapter(engine)
    settings = replace(settings, llm_provider="ollama", llm_attribution="auto",
                       llm_pov_attribution="auto",
                       dialogue_attribution_engine="v7-shadow")
    events: list[str] = []
    # Legacy assigns line 3? Legacy lines are numbered ordinal+1: 1..6. Cast sorted:
    # Addie=1, Jay=2, Rhea=3, Sam=4. Keep the target dialogue (ordinal 4, line 5) as Jay.
    # The legacy pass also resolves narrative voice through its routed client.
    legacy = LegacyClient(
        {"a": [[5, 2]]}, _voice("Addie", ["I, Addie, studied Jay."]),
        events=events)
    narration = NarrationClient(_voice("Addie", ["I, Addie, studied Jay."]),
                                events=events)
    v7 = V7Client({"Q1": "Addie"})
    original = v7.chat_structured

    def timed_structured(messages, **kwargs):
        events.append("v7")
        return original(messages, **kwargs)

    v7.chat_structured = timed_structured  # type: ignore[method-assign]
    responses = iter([_routed(legacy), _routed(v7)])
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: narration)
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: next(responses))

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    assert events[0] == "legacy"
    assert events[-1] == "v7"
    assert "POV/NARRATOR: Addie" in v7.calls[0][0][-1]["content"]
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        legacy_cached = db.get_chapter_attribution(conn, seeded["chapter"]["id"])
        v7_cached = db.get_dialogue_attribution_v7(conn, seeded["chapter"]["id"])
        proposals = db.list_dialogue_attribution_proposals_v7(
            conn, seeded["chapter"]["id"])
    target = next(row for row in rows if row["text"] == "Don't.")
    # Live rows remain the legacy result; v7 only recorded its proposal.
    assert target["character_id"] == seeded["by_name"]["Jay"]["id"]
    assert legacy_cached is not None
    assert v7_cached["status"] == "complete"
    assert bool(v7_cached["applied"]) is False
    untagged = next(item for item in proposals if item["text"] == "Don't.")
    assert untagged["proposed_name"] == "Addie"
    assert untagged["status"] == "resolved"

    # Cached shadow pass reuses legacy + shadow caches without any route probe.
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: pytest.fail("shadow cache was not reused"))
    monkeypatch.setattr(tts_job, "_cast_client",
                        lambda *args: pytest.fail("narration cache was not reused"))
    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])


def test_manual_correction_survives_v7_reset_and_is_excluded_from_prompt(
        engine, settings, monkeypatch) -> None:
    seeded = _seed_v7_chapter(engine)
    settings = replace(settings, llm_provider="ollama", llm_attribution="auto",
                       llm_pov_attribution="auto",
                       dialogue_attribution_engine="v7")
    dialogue = [row for row in seeded["segments"] if row["kind"] == "dialogue"]
    manual_row = next(row for row in dialogue if row["text"] == "Wait,")
    with engine.begin() as conn:
        db.record_dialogue_correction(
            conn, work_id=seeded["work"]["id"],
            segment_text_hash=manual_row["text_hash"], speaker_name="Addie",
            reason="operator")
        # Stale LLM guess on the untagged row must be reset to its baseline if the
        # pass leaves it unresolved.
        conn.execute(sa.update(db.narration_segments)
                     .where(db.narration_segments.c.id == dialogue[1]["id"])
                     .values(character_id=seeded["by_name"]["Rhea"]["id"],
                             attribution_source="llm"))
    narration = NarrationClient(_voice("Addie", ["I, Addie, studied Jay."]))
    v7 = V7Client({"Q1": "Nobody"})  # invalid -> unresolved baseline
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: narration)
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *args, **kwargs: _routed(v7))

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"])

    prompt = v7.calls[0][0][-1]["content"]
    assert "Wait," not in prompt
    with engine.connect() as conn:
        rows = {row["id"]: row for row in
                db.chapter_segments(conn, seeded["chapter"]["id"])}
        proposals = db.list_dialogue_attribution_proposals_v7(
            conn, seeded["chapter"]["id"])
        v7_cached = db.get_dialogue_attribution_v7(conn, seeded["chapter"]["id"])
    assert rows[manual_row["id"]]["character_id"] == seeded["by_name"]["Addie"]["id"]
    assert rows[manual_row["id"]]["attribution_source"] == "manual"
    assert rows[dialogue[1]["id"]]["character_id"] == seeded["by_name"]["Jay"]["id"]
    assert next(item for item in proposals if item["text"] == "Wait,")["status"] == "manual"
    assert v7_cached is None  # failed outcome is diagnostics only, never cached


def test_legacy_dialogue_pass_does_not_trigger_memory_handoff(
        engine, settings, monkeypatch) -> None:
    seeded = _seed_v7_chapter(engine)
    settings = replace(settings, llm_provider="ollama", llm_attribution="auto",
                       llm_pov_attribution="off",
                       dialogue_attribution_engine="legacy")
    events: list[str] = []
    legacy = LegacyClient({"a": [[5, 1]]}, events=events)
    legacy.provider = SimpleNamespace(
        id="ollama", base_url="http://127.0.0.1:11435",
        model="qwen3.5:4b-UD-Q3_K_XL", context_window=lambda: None)
    handoff = MemoryHandoff(
        settings,
        release_providers_fn=lambda: pytest.fail("legacy dialogue released TTS"),
        unload_fn=lambda *a, **k: pytest.fail("legacy dialogue unloaded Ollama"))
    monkeypatch.setattr(tts_job, "_attribution_route",
                        lambda *a, **k: ("lp|m|t", {"id": "lp", "max_tokens": 1200}))
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *a, **k: _routed(legacy))

    tts_job._attribute_chapter(engine, settings, seeded["chapter"], seeded["work"],
                               handoff=handoff)

    assert events == ["legacy"]
    assert handoff.released_tts is False
    assert handoff.models == ()
    assert handoff.close() is True
    with engine.connect() as conn:
        target = next(row for row in db.chapter_segments(
            conn, seeded["chapter"]["id"]) if row["text"] == "Don't.")
    assert target["character_id"] == seeded["by_name"]["Addie"]["id"]


def test_v7_required_route_errors_and_allowlist_fallback(engine, settings,
                                                        monkeypatch) -> None:
    seeded = _seed_v7_chapter(engine)
    base = replace(settings, llm_provider="ollama", llm_attribution="required",
                   llm_pov_attribution="auto", dialogue_attribution_engine="v7")
    monkeypatch.setattr(tts_job, "_cast_client", lambda *args: None)
    monkeypatch.setattr(tts_job.llm_registry, "open_task", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="route is unavailable"):
        tts_job._attribute_chapter(engine, base, seeded["chapter"], seeded["work"])

    monkeypatch.setattr(tts_job, "_attribution_route", lambda *a, **k: ("", None))
    with pytest.raises(RuntimeError, match="no attribution route"):
        tts_job._attribute_chapter(engine, base, seeded["chapter"], seeded["work"])

    # Remove the deterministic name tag so every dialogue group needs the model.
    with engine.begin() as conn:
        conn.execute(sa.update(db.narration_segments)
                     .where(db.narration_segments.c.chapter_id == seeded["chapter"]["id"],
                            db.narration_segments.c.text == "Jay said.")
                     .values(text="The room went quiet."))
    failing = V7Client(RuntimeError("model exploded"))
    monkeypatch.setattr(tts_job, "_attribution_route",
                        lambda *a, **k: ("lp|m|t", {"id": "lp", "max_tokens": 1200}))
    monkeypatch.setattr(tts_job.llm_registry, "open_task",
                        lambda *a, **k: _routed(failing))
    with pytest.raises(RuntimeError, match="chapter attribution failed"):
        tts_job._attribute_chapter(engine, base, seeded["chapter"], seeded["work"])

    # A work outside the allowlist uses legacy, not v7.
    allowed = replace(settings, llm_provider="ollama", llm_attribution="auto",
                      dialogue_attribution_engine="v7",
                      dialogue_attribution_v7_work_ids="bk_someone_else")
    assert tts_job._dialogue_engine(allowed, seeded["work"]) == "legacy"
    self_work = replace(allowed, dialogue_attribution_v7_work_ids=seeded["work"]["id"])
    assert tts_job._dialogue_engine(self_work, seeded["work"]) == "v7"
    assert tts_job._dialogue_engine(
        replace(self_work, dialogue_attribution_v7_work_ids=""), seeded["work"]) == "v7"


# ---------------------------------------------------------------- memory handoff


def test_memory_handoff_releases_once_unloads_verifies_and_is_idempotent(settings) -> None:
    calls = {"release": 0, "unload": [], "rss": 0, "available": 0}

    def release():
        calls["release"] += 1
        return 1

    def unload(base_url, model, timeout=120.0):
        calls["unload"].append((base_url, model, timeout))
        return True

    handoff = MemoryHandoff(
        settings, release_providers_fn=release, unload_fn=unload,
        rss_fn=lambda: 200 * 1024 * 1024,
        available_fn=lambda: 900 * 1024 * 1024)
    local = SimpleNamespace(id="ollama", base_url="http://127.0.0.1:11435/",
                            model="qwen3.5:4b-UD-Q3_K_XL")
    remote = SimpleNamespace(id="ollama", base_url="http://192.168.1.5:11434",
                             model="other")
    other = SimpleNamespace(id="llama_server", base_url="http://127.0.0.1:8080/v1",
                            model="other")
    assert local_ollama_target(local) == (
        "http://127.0.0.1:11435", "qwen3.5:4b-UD-Q3_K_XL")
    assert local_ollama_target(remote) is None
    assert local_ollama_target(other) is None

    assert handoff.before_call(other) is False
    assert handoff.before_call(remote) is False
    assert handoff.before_call(local) is True
    assert handoff.before_call(local) is True
    assert calls["release"] == 1
    assert handoff.released_tts is True
    assert handoff.close() is True
    assert calls["unload"] == [("http://127.0.0.1:11435",
                                "qwen3.5:4b-UD-Q3_K_XL", 120.0)]
    assert handoff.memory_verified is True
    # Repeated close must not unload again.
    assert handoff.close() is True
    assert len(calls["unload"]) == 1
    assert handoff.before_call(local) is False

    unsafe_rss = MemoryHandoff(
        settings, release_providers_fn=lambda: 1, unload_fn=lambda *a, **k: True,
        rss_fn=lambda: 2000 * 1024 * 1024,
        available_fn=lambda: 900 * 1024 * 1024)
    unsafe_rss.before_call(local)
    assert unsafe_rss.close() is False
    assert unsafe_rss.memory_verified is False

    unsafe_avail = MemoryHandoff(
        settings, release_providers_fn=lambda: 1, unload_fn=lambda *a, **k: True,
        rss_fn=lambda: 100 * 1024 * 1024,
        available_fn=lambda: 100 * 1024 * 1024)
    unsafe_avail.before_call(local)
    assert unsafe_avail.close() is False

    disabled = MemoryHandoff(
        replace(settings, llm_memory_handoff=False),
        release_providers_fn=lambda: pytest.fail("disabled handoff released TTS"),
        unload_fn=lambda *a, **k: pytest.fail("disabled handoff unloaded a model"))
    assert disabled.before_call(local) is False
    assert disabled.close() is True


def test_handoff_client_proxy_triggers_before_call(settings) -> None:
    events = []

    class Client:
        available = True
        provider = SimpleNamespace(id="ollama", base_url="http://127.0.0.1:11435",
                                   model="m")

        def chat(self, *args, **kwargs):
            events.append("chat")
            return "ok"

        def chat_json(self, *args, **kwargs):
            events.append("chat_json")
            return {}

        def chat_structured(self, *args, **kwargs):
            events.append("chat_structured")
            return {}

    handoff = MemoryHandoff(
        settings,
        release_providers_fn=lambda: events.append("release") or 1,
        unload_fn=lambda *a, **k: True,
        rss_fn=lambda: 100 * 1024 * 1024,
        available_fn=lambda: 900 * 1024 * 1024)
    wrapped = wrap_client(Client(), handoff)
    assert isinstance(wrapped, HandoffClient)
    assert wrap_client(wrapped, handoff) is wrapped
    assert wrapped.chat("x") == "ok"
    wrapped.chat_json("x")
    wrapped.chat_structured("x")
    assert events == ["release", "chat", "chat_json", "chat_structured"]
    handoff.close()
