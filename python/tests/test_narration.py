"""Lazy per-chapter narration attribution for voice selection."""

from __future__ import annotations

from dataclasses import replace

import pytest

import aab_db as db
from aab_llm.narration import (ChapterVoice, _name_in_evidence, _name_in_prose,
                               _sample_lines, _voice_from_answer, analyze_chapter_voice,
                               detect_narration_mode, resolve_narration_speaker)
from services.worker.worker.jobs import tts as tts_job


class FakeClient:
    available = True

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        if not self.responses:
            raise AssertionError("unexpected extra attribution call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _answer(name: str, evidence: list[str], confidence: float = 0.92) -> dict:
    return {"character_name": name, "evidence": evidence, "confidence": confidence}


def _voice(pov: str | None, evidence: list[str], mode: str = "first_person",
           confidence: float = 0.92) -> dict:
    return {"mode": mode, "pov_character": pov or "", "evidence": evidence,
            "confidence": confidence}


def _auto(settings):
    """Render settings with the chapter-voice layer explicitly enabled."""
    return replace(settings, llm_pov_attribution="auto", llm_attribution="auto")


def _seed_chapter(engine, *, text: str = "I, Addie, knew the truth.",
                  pov_label: str | None = None) -> dict:
    with engine.begin() as conn:
        work = db.create_work(conn, title="Book", author=None, language="en",
                              rights_basis="public_domain_us")
        revision = db.create_revision(conn, work_id=work["id"], source_path="unused.txt",
                                      language="en")
        chapter = db.insert_chapters(conn, revision["id"], [
            {"title": "One", "text": text, "pov_label": pov_label}])[0]
        rows = db.insert_characters(conn, work["id"], [
            {"name": "Addie", "aliases": ["Addie Reilly"]}, {"name": "Jay"}])
        db.insert_blocks(conn, chapter["id"], [{"kind": "narration", "text": text}])
        db.insert_segments(conn, revision["id"], chapter["id"], [
            {"kind": "narration", "text": text, "phon": "I",
             "speaker_kind": "unattributed"},
            {"kind": "narration", "text": "Nobody answered.", "phon": "no",
             "speaker_kind": "unattributed"},
            {"kind": "dialogue", "text": "\"Wait,\" Jay said.", "phon": "wait",
             "speaker_kind": "character", "character_id": rows[1]["id"]},
        ])
        db.ensure_voices(conn, work["id"], "fake", ["base", "voice_a", "voice_b"])
        return {"work": work, "chapter": chapter, "addie": rows[0], "jay": rows[1]}


def test_mode_distinguishes_narration_from_dialogue() -> None:
    first = detect_narration_mode(
        "I, Addie, knew the truth. My hands were shaking as I reached the door.")
    assert first.narration == "first_person"
    assert first.verified_by == "rules"

    third = detect_narration_mode("Jay walked into the room. She followed him quietly.")
    assert third.narration == "third_person"

    dialogue = detect_narration_mode(
        '"I will not go," Elizabeth said. "Then I shall stay," Darcy replied.')
    assert dialogue.narration == "dialogue_only"


def test_speaker_requires_accepted_name_and_verbatim_evidence() -> None:
    excerpt = "I, Addie, knew the truth. My hands were shaking."
    client = FakeClient(_answer("Addie", ["I, Addie, knew the truth"]))
    speaker = resolve_narration_speaker(excerpt, ["Addie", "Jay"], client)
    assert speaker.character_name == "Addie"
    assert speaker.verified_by == "llm"
    assert len(client.calls) == 1


def test_uncertain_or_fabricated_speakers_fall_back() -> None:
    excerpt = "I, Addie, knew the truth. My hands were shaking."
    unknown = resolve_narration_speaker(
        excerpt, ["Addie"], FakeClient(_answer("Nobody", ["I, Addie, knew the truth"])))
    assert unknown.character_name is None

    low = resolve_narration_speaker(
        excerpt, ["Addie"], FakeClient(_answer("Addie", ["I, Addie, knew the truth"], 0.2)))
    assert low.character_name is None

    fabricated = resolve_narration_speaker(
        excerpt, ["Addie"], FakeClient(_answer("Addie", ["I, Addie, ran away"])))
    assert fabricated.character_name is None

    no_first_person = FakeClient()
    speaker = resolve_narration_speaker(
        "Jay walked away. Addie followed him.", ["Addie"], no_first_person)
    assert speaker.character_name is None
    assert no_first_person.calls == []


def test_assign_narration_speaker_touches_only_narration(engine) -> None:
    seeded = _seed_chapter(engine)
    with engine.begin() as conn:
        changed = db.assign_narration_speaker(
            conn, seeded["chapter"]["id"], seeded["addie"]["id"])
    assert changed == 2

    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    narration = [row for row in rows if row["kind"] == "narration"]
    dialogue = [row for row in rows if row["kind"] == "dialogue"]
    assert all(row["character_id"] == seeded["addie"]["id"] for row in narration)
    assert all(row["speaker_kind"] == "character" for row in narration)
    assert dialogue[0]["character_id"] == seeded["jay"]["id"]


def test_lazy_attribution_binds_all_first_person_prose(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine, pov_label="The Diamond")
    client = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert len(client.calls) == 1
    assert decision["state"] == "bound"
    assert decision["would_bind"] == 2
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        voice = db.get_chapter_narration_voice(conn, seeded["chapter"]["id"])
    narration = [row for row in rows if row["kind"] == "narration"]
    dialogue = [row for row in rows if row["kind"] == "dialogue"]
    assert all(row["character_id"] == seeded["addie"]["id"] for row in narration)
    assert all(row["attribution_source"] == "chapter_pov" for row in narration)
    assert dialogue[0]["character_id"] == seeded["jay"]["id"]
    assert voice["state"] == "bound"
    assert voice["character_id"] == seeded["addie"]["id"]


def test_shadow_computes_diff_without_writing_segments(engine, settings,
                                                       monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, replace(settings, llm_pov_attribution="shadow"),
        seeded["chapter"], seeded["work"])

    assert decision["state"] == "bound"
    assert decision["would_bind"] == 2
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        voice = db.get_chapter_narration_voice(conn, seeded["chapter"]["id"])
    narration = [row for row in rows if row["kind"] == "narration"]
    assert all(row["character_id"] is None for row in narration)
    assert voice["state"] == "shadow:bound"
    assert voice["character_id"] == seeded["addie"]["id"]


def test_shadow_decision_is_not_reused_by_auto(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    shadow = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: shadow)
    tts_job._attribute_narration(
        engine, replace(settings, llm_pov_attribution="shadow"),
        seeded["chapter"], seeded["work"])

    auto = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: auto)
    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert len(auto.calls) == 1
    with engine.connect() as conn:
        voice = db.get_chapter_narration_voice(conn, seeded["chapter"]["id"])
    assert voice["state"] == "bound"


def test_second_render_reuses_chapter_voice_decision(engine, settings,
                                                     monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)
    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    no_more = FakeClient()
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: no_more)
    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert no_more.calls == []


def test_third_person_chapter_keeps_the_base_voice(engine, settings,
                                                   monkeypatch) -> None:
    seeded = _seed_chapter(engine, text="Jay walked into the room. He waited.")
    client = FakeClient(_voice(None, ["Jay walked into the room"], mode="third_person"))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "third_person"
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        voice = db.get_chapter_narration_voice(conn, seeded["chapter"]["id"])
    narration = [row for row in rows if row["kind"] == "narration"]
    assert all(row["character_id"] is None for row in narration)
    assert voice["state"] == "third_person"


def test_first_person_without_a_name_is_flagged_not_guessed(engine, settings,
                                                             monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(_voice(None, ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "unresolved"
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
        voice = db.get_chapter_narration_voice(conn, seeded["chapter"]["id"])
    assert all(row["character_id"] is None for row in rows if row["kind"] == "narration")
    assert voice["state"] == "unresolved"


def test_unresolved_decision_is_retried_on_the_next_render(engine, settings,
                                                           monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    first = FakeClient(_voice(None, ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: first)
    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])
    assert decision["state"] == "unresolved"

    second = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: second)
    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "bound"
    assert len(second.calls) == 1


def test_transient_voice_error_is_not_cached(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(RuntimeError("provider down"))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "unclear"
    with engine.connect() as conn:
        assert db.get_chapter_narration_voice(conn, seeded["chapter"]["id"]) is None

    retry = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: retry)
    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "bound"
    assert len(retry.calls) == 1


def test_required_mode_fails_an_unresolved_first_person_chapter(engine, settings,
                                                                monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(_voice(None, ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    with pytest.raises(RuntimeError, match="narration voice unresolved"):
        tts_job._attribute_narration(
            engine, replace(_auto(settings), llm_pov_attribution="required"),
            seeded["chapter"], seeded["work"])


def test_evidence_from_dialogue_only_is_not_a_pov_answer(engine, settings,
                                                         monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    client = FakeClient(_voice("Addie", ['"Wait," Jay said.']))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    decision = tts_job._attribute_narration(
        engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert decision["state"] == "unresolved"


def test_operator_override_wins_and_clearing_it_restores_auto(engine, settings,
                                                              monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    with engine.begin() as conn:
        db.set_narration_override(conn, seeded["work"]["id"],
                                  int(seeded["chapter"]["ordinal"]),
                                  seeded["jay"]["id"])
    no_model = FakeClient()
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: no_model)
    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert no_model.calls == []
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    assert all(row["character_id"] == seeded["jay"]["id"]
               for row in rows if row["kind"] == "narration")

    with engine.begin() as conn:
        db.clear_narration_override(conn, seeded["work"]["id"],
                                    int(seeded["chapter"]["ordinal"]))
    client = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)
    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert len(client.calls) == 1
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    assert all(row["character_id"] == seeded["addie"]["id"]
               for row in rows if row["kind"] == "narration")


def test_manual_per_line_narration_is_preserved(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    manual = next(row for row in rows if row["text"] == "Nobody answered.")
    with engine.begin() as conn:
        db.apply_attribution(conn, seeded["chapter"]["id"],
                             {manual["id"]: seeded["jay"]["id"]}, source="manual")
    client = FakeClient(_voice("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    by_text = {row["text"]: row for row in rows if row["kind"] == "narration"}
    assert by_text["I, Addie, knew the truth."]["character_id"] == seeded["addie"]["id"]
    assert by_text["Nobody answered."]["character_id"] == seeded["jay"]["id"]


def test_existing_chapter_voice_binding_needs_no_call(engine, settings,
                                                      monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    with engine.begin() as conn:
        db.assign_narration_speaker(
            conn, seeded["chapter"]["id"], seeded["addie"]["id"],
            source="chapter_pov")
    client = FakeClient()
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    tts_job._attribute_narration(engine, _auto(settings), seeded["chapter"], seeded["work"])

    assert client.calls == []


def test_sampled_excerpt_reaches_a_name_used_late(engine) -> None:
    lines = [{"kind": "narration", "text": f"We walked on. Step {index}."}
             for index in range(200)]
    lines.append({"kind": "narration", "text": "Geez, Addie, I thought."})
    sampled = _sample_lines(lines, 2000)
    assert any("Addie" in line["text"] for line in sampled)


def test_sampled_excerpt_prioritises_a_name_in_the_middle() -> None:
    lines = [{"kind": "narration", "text": "I walked on and thought about my day. " * 8}
             for _ in range(400)]
    lines[200] = {"kind": "narration",
                  "text": "Geez, Addie, what if she hates her freckles? Dumbass."}
    sampled = _sample_lines(lines, 10000, ["Addie"])
    assert any("Geez, Addie" in line["text"] for line in sampled)


def test_analyze_chapter_voice_sees_a_mid_chapter_self_address() -> None:
    lines = [{"kind": "narration", "text": "I walked on and thought about my day. " * 8}
             for _ in range(400)]
    lines[200] = {"kind": "narration",
                  "text": "Geez, Addie, what if she hates her freckles? Dumbass."}
    lines.append({"kind": "dialogue", "text": "Goddammit, Addie,"})
    client = FakeClient(_voice("Addie", [
        "I walked on and thought about my day",
        "Geez, Addie, what if she hates her freckles",
    ]))
    voice = analyze_chapter_voice(
        lines, [{"canonical_name": "Addie", "aliases": []}, {"canonical_name": "Jay"}],
        client, context_chars=10000)
    assert voice.character_name == "Addie"
    assert "Geez, Addie" in client.calls[0]


def test_analyze_chapter_voice_binds_a_late_name() -> None:
    lines = [{"kind": "narration", "text": f"I kept walking. Step {index}."}
             for index in range(200)]
    lines.append({"kind": "narration", "text": "Geez, Addie, I thought."})
    client = FakeClient(_voice("Addie", ["Geez, Addie, I thought"]))
    voice = analyze_chapter_voice(
        lines, [{"canonical_name": "Addie", "aliases": []}, {"canonical_name": "Jay"}],
        client, context_chars=2000)
    assert voice.character_name == "Addie"
    assert voice.verified_by == "llm"


def test_dialogue_address_binds_when_the_name_is_in_the_prose() -> None:
    lines = [
        {"kind": "narration", "text": "I thump my head against the headrest."},
        {"kind": "narration", "text": "Geez, Addie, what if she hates her freckles?"},
        {"kind": "dialogue", "text": "Goddammit, Addie,"},
    ]
    client = FakeClient(_voice("Addie", ["Goddammit, Addie,"]))
    voice = analyze_chapter_voice(
        lines, [{"canonical_name": "Addie", "aliases": []}], client)
    assert voice.character_name == "Addie"


def test_dialogue_only_name_cannot_become_the_narrator() -> None:
    lines = [
        {"kind": "narration", "text": "I thump my head against the headrest."},
        {"kind": "dialogue", "text": "Goddammit, Addie,"},
    ]
    client = FakeClient(_voice("Addie", ["Goddammit, Addie,"]))
    voice = analyze_chapter_voice(
        lines, [{"canonical_name": "Addie", "aliases": []}], client)
    assert voice.character_name is None


def test_retry_binds_when_the_first_answer_is_conservative() -> None:
    lines = [{"kind": "narration", "text": "I walked on. " * 20}
             for _ in range(60)]
    lines[30] = {"kind": "narration",
                 "text": "Geez, Addie, what if she hates her freckles?"}
    client = FakeClient(
        _voice(None, ["I walked on"]),
        {"pov_character": "Addie",
         "evidence": ["Geez, Addie, what if she hates her freckles"],
         "confidence": 0.9},
    )
    voice = analyze_chapter_voice(
        lines, [{"canonical_name": "Addie", "aliases": []}],
        client, context_chars=4000)
    assert voice.character_name == "Addie"
    assert len(client.calls) == 2


def test_short_names_need_a_whole_word_match() -> None:
    assert not _name_in_evidence("Mme", ["It was summer in the city."])
    assert _name_in_evidence("Mme", ["Mme. M. smiled."])
    assert not _name_in_prose("Mme", [{"kind": "narration",
                                      "text": "It was summer in the city."}])
    assert _name_in_prose("Mme", [{"kind": "narration", "text": "Mme. M. smiled."}])


def test_a_first_person_chapter_cannot_be_recorded_as_third_person() -> None:
    lines = [{"kind": "narration", "text": "I cried in alarm."},
             {"kind": "narration", "text": "I said, infected by her laughter."}]
    excerpt = "I cried in alarm. I said, infected by her laughter."
    voice = _voice_from_answer(
        {"mode": "third_person", "evidence": ["I cried in alarm."], "confidence": 0.9},
        ["Nastenka"], lines, excerpt)
    assert voice.mode == "first_person"
    assert voice.character_name is None


def test_a_real_third_person_chapter_stays_third_person() -> None:
    lines = [{"kind": "narration", "text": "He walked into the room."},
             {"kind": "narration", "text": "She followed him quietly."}]
    excerpt = "He walked into the room. She followed him quietly."
    voice = _voice_from_answer(
        {"mode": "third_person", "evidence": ["He walked into the room."],
         "confidence": 0.9}, ["Nastenka"], lines, excerpt)
    assert voice.mode == "third_person"


def test_voice_hash_tracks_narration_assignment(engine) -> None:
    seeded = _seed_chapter(engine)
    with engine.connect() as conn:
        before = db.current_voice_hash(conn, seeded["chapter"]["id"])
        db.assign_narration_speaker(
            conn, seeded["chapter"]["id"], seeded["addie"]["id"])
        after = db.current_voice_hash(conn, seeded["chapter"]["id"])
    assert before and after and before != after
