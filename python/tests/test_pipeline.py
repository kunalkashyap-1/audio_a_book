from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import sqlalchemy as sa

import aab_db as db
from aab_jobs import drain
from aab_llm.client import ChatClient
from aab_providers.fake import FakeProvider
from aab_tts import POLICY_VERSION, render_key, speakable
from services.worker.worker.jobs.common import get_provider
from services.worker.worker.main import HANDLERS


def seed_book(engine, settings, path: Path, title: str = "The Orchard") -> dict:
    """Do exactly what the upload endpoint does, minus HTTP."""
    stored = settings.media_dir / "uploads" / f"{path.stem}-{title.replace(' ', '_')}.txt"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(path.read_bytes())

    with engine.begin() as conn:
        work = db.create_work(conn, title=title, author="Test Author", language="en",
                              rights_basis="public_domain_us")
        revision = db.create_revision(conn, work_id=work["id"],
                                      source_path=str(stored), language="en")
        db.enqueue(conn, kind="ingest.revision", target_type="revision",
                   target_id=revision["id"], priority=10,
                   idempotency_key=f"ingest:{revision['id']}")
    return {"work": work, "revision": revision}


def render_chapter(engine, settings, chapter: dict, key_suffix: str = "") -> str:
    provider = get_provider(settings)
    with engine.begin() as conn:
        render_set = db.get_or_create_render_set(
            conn, chapter_id=chapter["id"], revision_id=chapter["revision_id"],
            policy_version=POLICY_VERSION, model_family=provider.model_id,
        )
        db.enqueue(conn, kind="tts.chapter", target_type="render_set",
                   target_id=render_set["id"], priority=10,
                   idempotency_key=f"tts:{render_set['id']}{key_suffix}")
    return render_set["id"]


def count_renders(engine) -> int:
    with engine.connect() as conn:
        return int(conn.execute(
            sa.select(sa.func.count()).select_from(db.audio_renders)).scalar_one())


def test_ingest_cleans_scanned_ocr_furniture_before_storing(engine, settings,
                                                            tmp_path) -> None:
    """A scanned import stores clean segments, not page headers or scanner watermarks."""
    watermark = "CC-0. Nanaji Deshmukh Library, BJP, Jammu. Digitized by eGangotri"
    body = "वह बोला कि यह बात सच है और उसने बहुत देर तक सोचा।"
    header = "गुनाहों का देवता"
    paragraphs = [body]
    for page in range(1, 7):
        paragraphs.extend([f"{header} : {page}", watermark, body])
    source = tmp_path / "scanned.txt"
    source.write_text("अध्याय एक\n\n" + "\n\n".join(paragraphs))

    seeded = seed_book(engine, settings, source, title="Scanned Hindi")
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        work = db.get_work(conn, seeded["work"]["id"])
        chapters = db.list_chapters(conn, work["id"])
        segments = db.chapter_segments(conn, chapters[0]["id"])
    texts = [segment["text"] for segment in segments]
    assert work["language"] == "hi"
    assert not any("eGangotri" in text for text in texts)
    assert not any(text.startswith(header) for text in texts)
    assert body in texts
    # Furniture is dropped before segmentation, so no leftover empty lines remain.
    assert all(text.strip() for text in texts)
    # Every removal is written to the diff log (kept for a week by default).
    logs = list((settings.home / "logs" / "text-cleanup").glob("*.jsonl"))
    assert logs, "the hygiene diff log should exist"
    entries = [line for line in logs[0].read_text().splitlines()]
    assert any('"archive-stamp"' in line or '"running-head"' in line for line in entries)


HINDI = (
    "अध्याय एक\n\n"
    "यह एक लंबा हिन्दी गद्य है जिसमें भगवान श्रीकृष्ण के उपदेशों का वर्णन किया गया है। "
    "मनुष्य को अपने कर्तव्य का पालन करते हुए कर्म में स्थिर रहना चाहिए। "
    "जो व्यक्ति फल की चिंता छोड़कर कर्म करता है, वही सच्चा योगी कहलाता है।\n\n"
    "दूसरा अनुच्छेद भी हिन्दी में लिखा गया है और इसमें पर्याप्त अक्षर हैं। "
    "यह पाठ संस्कृत श्लोकों और हिन्दी व्याख्या का मिश्रण है। "
    "श्रीमद्भागवतमहापुराण में भक्ति और ज्ञान का विस्तार से वर्णन मिलता है।\n"
)


class _EnglishOnlyProvider(FakeProvider):
    """A real engine that reports support for English only."""

    is_fake = False

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps["languages"] = ["en"]
        return caps


def test_ingest_detects_devanagari_and_uses_hindi_segments(engine, settings,
                                                            tmp_path) -> None:
    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, settings, source)  # upload form declared English
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        work = db.get_work(conn, seeded["work"]["id"])
        revision = db.get_revision(conn, seeded["revision"]["id"])
        chapters = db.list_chapters(conn, work["id"])
        segments = db.chapter_segments(conn, chapters[0]["id"])

    assert work["language"] == "hi"
    assert revision["language"] == "hi"
    assert work["status"] == "ready"
    assert segments
    assert {segment["language"] for segment in segments} == {"hi"}


def test_ingest_stops_before_segments_when_the_engine_cannot_speak_the_text(
    engine, settings, tmp_path, monkeypatch
) -> None:
    from services.worker.worker.jobs import ingest as ingest_job

    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, settings, source)
    monkeypatch.setattr(ingest_job, "get_provider",
                        lambda *args, **kwargs: _EnglishOnlyProvider())

    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        work = db.get_work(conn, seeded["work"]["id"])
        revision = db.get_revision(conn, seeded["revision"]["id"])
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "ingest.revision")
        ).mappings().one()
        chapters = db.list_chapters(conn, work["id"])
    assert work["language"] == "hi"
    assert work["status"] == "failed"
    assert revision["status"] == "failed"
    assert chapters == []  # no cast/segment work or compute started
    assert job["state"] == "failed"
    assert job["error"]["code"] == "unsupported_language"
    assert "'hi'" in job["error"]["message"]


def test_ingest_produces_chapters_cast_and_segments(engine, settings, sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        work = db.get_work(conn, seeded["work"]["id"])
        chapters = db.list_chapters(conn, work["id"])
        assert work["status"] == "ready"
        assert len(chapters) == 2
        assert [c["title"] for c in chapters] == ["Chapter I", "Chapter II"]

        segments = db.chapter_segments(conn, chapters[0]["id"])
        assert len(segments) >= 6
        assert {s["speaker_kind"] for s in segments} == {"unattributed", "character"}
        speakers = {s["canonical_name"] for s in segments if s["character_id"]}
        assert "Elizabeth" in speakers
        assert "Darcy" in speakers

        profiles = db.list_voice_profiles(conn, work["id"])
        assert any(p["character_id"] is None for p in profiles)
        # the base voice and every character have distinct presets
        presets = [p["preset_id"] for p in profiles]
        assert len(presets) == len(set(presets))


def test_llm_verification_removes_idiom_characters(engine, settings, tmp_path,
                                                   monkeypatch) -> None:
    text = """CHAPTER I

Even God would say this is a fine morning. Fuck, this is absurd. Even God would say Fuck
is too much. "I will not go," Elizabeth said.

"Then I shall stay," Darcy replied.

CHAPTER II

God knows why she smiled. Elizabeth laughed and Darcy looked away.
"""
    source = tmp_path / "verified.txt"
    source.write_text(text)

    class VerifyingClient:
        available = True

        def __init__(self):
            self.calls = []

        def chat_json(self, messages, **kwargs):
            self.calls.append(messages)
            text = messages[0]["content"] if isinstance(messages, list) else str(messages)
            return {
                "decisions": [
                    {"input_name": "Elizabeth", "accept": True,
                     "canonical_name": "Elizabeth Harding", "role": "protagonist",
                     "aliases": ["Elizabeth"], "evidence": ["I will not go"],
                     "voice": {"gender_presentation": "f", "gender_confidence": 0.9,
                               "age_band": "adult", "accent_hint": "gb", "notes": []}},
                    {"input_name": "Darcy", "accept": True, "canonical_name": "Darcy",
                     "role": "character", "aliases": [], "evidence": ["Then I shall stay"],
                     "voice": {"gender_presentation": "m", "gender_confidence": 0.9,
                               "age_band": "adult", "accent_hint": "gb", "notes": []}},
                    {"input_name": "God", "accept": False,
                     "reason": "idiomatic exclamation"},
                    {"input_name": "Fuck", "accept": False,
                     "reason": "profanity, not a character"},
                ],
                "additional_characters": [],
            }

    client = VerifyingClient()
    from services.worker.worker.jobs import ingest as ingest_job
    monkeypatch.setattr(
        ingest_job, "_resolve_clients",
        lambda engine, loaded: ingest_job._Clients(
            vision=client, chapters=client, cast=client, stamp="test"))
    verified_settings = replace(settings, llm_verify_cast="required")
    seeded = seed_book(engine, verified_settings, source)
    drain(engine, verified_settings.worker_id, HANDLERS, verified_settings)

    with engine.connect() as conn:
        names = {row["canonical_name"] for row in db.list_characters(
            conn, seeded["work"]["id"])}
        profiles = db.list_voice_profiles(conn, seeded["work"]["id"])
        speaker_names = {
            row["canonical_name"] for row in db.chapter_segments(
                conn, db.list_chapters(conn, seeded["work"]["id"])[0]["id"])
            if row["character_id"]
        }

    assert "God" not in names
    assert "Fuck" not in names
    assert "Elizabeth Harding" in names
    assert "Darcy" in names
    assert {row["canonical_name"] or "Base voice" for row in profiles} == {
        "Base voice", "Elizabeth Harding", "Darcy"}
    assert "Elizabeth Harding" in speaker_names
    assert client.calls, "the final cast went through the LLM verifier"
    assert any("even god would say" in str(call).lower() for call in client.calls)


def test_llm_chapter_titles_are_stored(engine, settings, tmp_path, monkeypatch) -> None:
    text = """CHAPTER I

Down the Rabbit-Hole

Alice was beginning to get very tired of sitting by her sister on the bank
and of having nothing to do.

CHAPTER II

The Pool of Tears

"Curiouser and curiouser!" cried Alice, and she was so much surprised that
she forgot how to speak good English.
"""
    source = tmp_path / "titles.txt"
    source.write_text(text)

    class TitlingClient:
        available = True

        def __init__(self):
            self.calls = []

        def chat_json(self, messages, **kwargs):
            self.calls.append(messages)
            return {
                "chapters": [{"index": 0, "name": "Down the Rabbit-Hole"},
                             {"index": 1, "name": "The Pool of Tears"}],
                "decisions": [],
                "additional_characters": [],
            }

    client = TitlingClient()
    from services.worker.worker.jobs import ingest as ingest_job
    monkeypatch.setattr(
        ingest_job, "_resolve_clients",
        lambda engine, loaded: ingest_job._Clients(
            vision=client, chapters=client, cast=client, stamp="test"))
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        titles = [row["title"] for row in db.list_chapters(
            conn, seeded["work"]["id"])]
    assert titles == ["Chapter I: Down the Rabbit-Hole",
                      "Chapter II: The Pool of Tears"]


def test_scoped_cast_keeps_only_chapter_characters() -> None:
    from services.worker.worker.jobs.tts import _scoped_cast
    characters = [
        {"id": "c1", "canonical_name": "Nastenka", "aliases": []},
        {"id": "c2", "canonical_name": "Arkady", "aliases": []},
        {"id": "c3", "canonical_name": "Mme", "aliases": ["Mme. M."]},
    ]
    kept = _scoped_cast(characters, "Nastenka said hello.",
                        [{"character_id": None, "text": "Nastenka said hello."}])
    assert [character["id"] for character in kept] == ["c1"]
    assigned = _scoped_cast(characters, "nothing here",
                            [{"character_id": "c2", "text": "nothing here"}])
    assert [character["id"] for character in assigned] == ["c2"]


def test_render_produces_a_playable_manifest(engine, settings, sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
    render_set_id = render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        render_set = db.get_render_set(conn, render_set_id)
        chapter = db.get_chapter(conn, chapter["id"])
        work = db.get_work(conn, seeded["work"]["id"])

    assert render_set["status"] == "ready"
    assert render_set["progress"] == render_set["total"] > 0
    assert render_set["master_path"]

    master = settings.media_dir / render_set["master_path"]
    assert master.exists() and master.stat().st_size > 1000

    manifest = json.loads((settings.media_dir / render_set["manifest_path"]).read_text())
    assert manifest["complete"] is True
    assert manifest["rendered_count"] == manifest["segment_count"]
    assert manifest["duration_ms"] > 10_000
    assert manifest["master_url"].startswith("/media/")
    assert all(seg["render_key"].startswith("rk1:") for seg in manifest["segments"])
    speakers = {seg["speaker"] for seg in manifest["segments"]}
    assert {"Elizabeth", "Darcy"} <= speakers


def test_second_request_renders_nothing(engine, settings, sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]

    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)
    after_first = count_renders(engine)

    # A different caller (different idempotency key) asks for the same chapter again.
    render_chapter(engine, settings, chapter, key_suffix=":manual")
    before = count_renders(engine)
    drain(engine, settings.worker_id, HANDLERS, settings)
    assert count_renders(engine) == before
    assert after_first == before


def test_duplicate_enqueue_is_a_no_op(engine, settings, sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    with engine.begin() as conn:
        _, created_first = db.enqueue(
            conn, kind="ingest.revision", target_type="revision",
            target_id=seeded["revision"]["id"], priority=10,
            idempotency_key=f"ingest:{seeded['revision']['id']}")
    assert created_first is False


def test_identical_line_in_two_books_shares_one_render(engine, settings,
                                                      sample_path) -> None:
    """The whole point of the cache: a second book with the same line pays nothing."""
    first = seed_book(engine, settings, sample_path, title="Book One")
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, first["work"]["id"])[0]
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)
    renders_after_first = count_renders(engine)

    second = seed_book(engine, settings, sample_path, title="Book Two")
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter_two = db.list_chapters(conn, second["work"]["id"])[0]
    render_chapter(engine, settings, chapter_two)
    drain(engine, settings.worker_id, HANDLERS, settings)

    assert count_renders(engine) == renders_after_first

    with engine.connect() as conn:
        render_set = db.active_render_set(conn, chapter_two["id"])
    assert render_set["status"] == "ready"


def test_voice_change_invalidates_only_that_character(engine, settings,
                                                      sample_path) -> None:
    seeded = seed_book(engine, settings, sample_path)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.begin() as conn:
        profiles = db.list_voice_profiles(conn, seeded["work"]["id"])
        character = next(p for p in profiles if p["character_id"])
        conn.execute(sa.update(db.voice_profiles)
                     .where(db.voice_profiles.c.id == character["id"])
                     .values(revision=2, preset_id="af_bella"))

    # A new set is required because the voice identity changed for one speaker only.
    with engine.connect() as conn:
        chapter = db.get_chapter(conn, chapter["id"])
    render_set_id = render_chapter(engine, settings, chapter, key_suffix=":v2")
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        renders = conn.execute(
            sa.select(db.audio_renders.c.voice_profile_id,
                      db.audio_renders.c.voice_profile_rev,
                      sa.func.count()).group_by(db.audio_renders.c.voice_profile_id,
                                                db.audio_renders.c.voice_profile_rev)
        ).all()
    base = next(p for p in profiles if p["character_id"] is None)
    revisions = {(profile_id, rev) for profile_id, rev, _ in renders}
    # The base voice was never re-rendered; the changed character exists at both revisions.
    assert {rev for profile_id, rev in revisions if profile_id == base["id"]} == {1}
    assert {rev for profile_id, rev in revisions if profile_id == character["id"]} == {1, 2}


def test_private_work_is_not_in_public_listing(engine, settings, sample_path) -> None:
    """The catalogue is a sharing surface, not a filesystem listing."""
    shared = seed_book(engine, settings, sample_path, title="Shared Book")
    with engine.begin() as conn:
        private = db.create_work(conn, title="Private Draft", author=None, language="en",
                                 rights_basis="user_upload_private")

    with engine.connect() as conn:
        public_ids = {w["id"] for w in db.list_works(conn, shareable_only=True)}
        all_ids = {w["id"] for w in db.list_works(conn)}

    assert shared["work"]["id"] in public_ids
    assert private["id"] not in public_ids
    assert private["id"] in all_ids


def test_render_key_ignores_book_identity(engine, settings, sample_path) -> None:
    provider = get_provider(settings)
    voice = {"src": "preset", "preset_id": "af_heart", "rev": 1}
    model = {"id": provider.model_id, "ver": provider.model_version,
             "w": provider.weights_sha256}
    text = "You are mistaken, Mr. Darcy."
    kwargs = dict(
        text=text, phon=speakable(text), lang="en", voice=voice, model=model,
        params={"seed": 7, "t_bp": 7000, "p_bp": 9000, "s_pm": 1000},
        perf={"emotion": "neutral", "intensity": 1, "pace": "normal", "style": "plain"},
        policy=POLICY_VERSION, pre="pre-2026-11-a",
    )
    a = render_key(spk="af_heart", **kwargs)
    b = render_key(spk="af_heart", **kwargs)
    assert a == b
    assert render_key(spk="af_bella", **kwargs) != a


def test_failed_ingest_leaves_no_partial_content(engine, settings, sample_path,
                                                 monkeypatch) -> None:
    """A crash mid-ingest must roll back chapter/segment rows so a retry starts clean."""
    seeded = seed_book(engine, settings, sample_path, title="Broken Book")
    real = db.insert_segments
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("simulated ingest crash")
        return real(*args, **kwargs)

    monkeypatch.setattr("services.worker.worker.jobs.ingest.db.insert_segments", flaky)
    drain(engine, settings.worker_id, HANDLERS, settings)

    revision_id = seeded["revision"]["id"]
    with engine.connect() as conn:
        revision = db.get_revision(conn, revision_id)
        chapters = conn.execute(
            sa.select(sa.func.count()).select_from(db.chapters)
            .where(db.chapters.c.revision_id == revision_id)
        ).scalar_one()
        segments = conn.execute(
            sa.select(sa.func.count()).select_from(db.narration_segments)
            .where(db.narration_segments.c.revision_id == revision_id)
        ).scalar_one()
        job = db.list_jobs(conn, kind="ingest.revision")["items"][0]

    assert revision["status"] == "failed"
    assert chapters == 0
    assert segments == 0
    assert job["state"] == "failed"
