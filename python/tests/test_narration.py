"""Lazy per-chapter narration attribution for voice selection."""

from __future__ import annotations

import pytest

import aab_db as db
from aab_llm.narration import detect_narration_mode, resolve_narration_speaker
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
            {"kind": "narration", "text": "I, Addie, knew the truth.", "phon": "I",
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


def test_lazy_attribution_uses_one_cast_route_call(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine, pov_label="The Diamond")
    client = FakeClient(_answer("Addie", ["I, Addie, knew the truth"]))
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    tts_job._attribute_narration(engine, settings, seeded["chapter"], seeded["work"])

    assert len(client.calls) == 1
    with engine.connect() as conn:
        rows = db.chapter_segments(conn, seeded["chapter"]["id"])
    assert [row["character_id"] for row in rows if row["kind"] == "narration"] == [
        seeded["addie"]["id"], seeded["addie"]["id"]]


def test_already_attributed_chapter_needs_no_llm_call(engine, settings, monkeypatch) -> None:
    seeded = _seed_chapter(engine)
    with engine.begin() as conn:
        db.assign_narration_speaker(
            conn, seeded["chapter"]["id"], seeded["addie"]["id"])
    client = FakeClient()
    monkeypatch.setattr(tts_job, "_cast_client", lambda engine, settings: client)

    tts_job._attribute_narration(engine, settings, seeded["chapter"], seeded["work"])

    assert client.calls == []


def test_voice_hash_tracks_narration_assignment(engine) -> None:
    seeded = _seed_chapter(engine)
    with engine.connect() as conn:
        before = db.current_voice_hash(conn, seeded["chapter"]["id"])
        db.assign_narration_speaker(
            conn, seeded["chapter"]["id"], seeded["addie"]["id"])
        after = db.current_voice_hash(conn, seeded["chapter"]["id"])
    assert before and after and before != after
