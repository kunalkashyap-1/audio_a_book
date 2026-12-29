"""Phase 4: audio QC, voice factory, provider router, worker QC integration."""

from __future__ import annotations

import array
import json
import math
import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import aab_db as db
from aab_core import Settings
from aab_providers import (AudioPart, ProviderError, ProviderUnavailable, TTSLine,
                           UnsupportedLanguage, Voice, require_supported_languages,
                           supported_languages, unsupported_languages)
from aab_providers.fake import FakeProvider
from aab_providers.kokoro import KokoroProvider
from aab_providers.router import (FakeFallbackBlocked, ProviderRouter,
                                  build_provider_chain)
from aab_tts.qc import qc_part, qc_roundtrip
from aab_tts.voices import (persona_candidates, pick_voice, presets_for_language,
                            voice_for)
from services.api.app import create_app

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


def _part(duration_s: float = 0.5, peak: float = 0.5) -> AudioPart:
    sr = 24000
    n = int(duration_s * sr)
    samples = array.array("h", bytes(2 * n))
    for i in range(n):
        samples[i] = int(32767 * peak * math.sin(2 * math.pi * 440 * i / sr))
    return AudioPart(line_id="s1", pcm=samples.tobytes(), sample_rate=sr,
                     duration_ms=int(duration_s * 1000))


# TTS text boundary ------------------------------------------------------

def test_speakable_strips_spaced_page_markers() -> None:
    from aab_tts import speakable

    assert speakable("[3]") == ""
    assert speakable("[ 4 ]") == ""
    assert speakable("  [ 12 ]  ") == ""
    assert speakable("Chapter [ 4 ]") == "Chapter"


def test_speakable_normalises_unsupported_codepoints() -> None:
    from aab_tts import speakable

    # Escaped inputs keep the public test file free of a copy-paste trigger.
    assert speakable("a \u201e b") == 'a " b'
    assert speakable("a \u201a b") == "a ' b"
    assert speakable("\u090b\u0937\u093f") == "\u0930\u093f\u0937\u093f"
    assert speakable("Hello world.") == "Hello world."


def test_has_speech_uses_the_tts_form() -> None:
    from services.worker.worker.jobs.tts import _has_speech

    assert not _has_speech("[3]")
    assert not _has_speech("[ 4 ]")
    assert not _has_speech("\u2014 \u2019")
    assert _has_speech("Hello.")


def test_new_master_refits_saved_listening_positions(engine, settings, tmp_path) -> None:
    """A shorter re-render must not leave a saved position past the new end."""
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    from test_pipeline import render_chapter

    chapter = _prepare_chapter(
        engine, settings, tmp_path, "Chapter One\n\nHello world.\n\nAnother line.\n")
    render_set_id = render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        render_set = db.get_render_set(conn, render_set_id)
        manifest = json.loads(
            (settings.media_dir / render_set["manifest_path"]).read_text())
        work_id = db.work_for_chapter(conn, chapter["id"])["id"]
        total = int(manifest["duration_ms"])
    assert total > 0

    with engine.begin() as conn:
        beyond = db.create_user(conn, email="beyond@example.com", password_hash="x")
        inside = db.create_user(conn, email="inside@example.com", password_hash="x")
        db.upsert_progress(conn, user_id=beyond["id"], work_id=work_id,
                           chapter_id=chapter["id"], position_ms=total + 60_000,
                           duration_ms=total)
        db.upsert_progress(conn, user_id=inside["id"], work_id=work_id,
                           chapter_id=chapter["id"], position_ms=total // 2,
                           duration_ms=total)

    # A second render republishes the master and reconciles saved positions.
    render_chapter(engine, settings, chapter, key_suffix="-again")
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        reset = db.get_progress(conn, user_id=beyond["id"], chapter_id=chapter["id"])
        kept = db.get_progress(conn, user_id=inside["id"], chapter_id=chapter["id"])
    assert reset["position_ms"] == 0
    assert reset["duration_ms"] == total
    assert kept["position_ms"] == total // 2
    assert kept["duration_ms"] == total


# QC ---------------------------------------------------------------------

def test_qc_passes_clean_tone() -> None:
    assert qc_part(_part(0.5, 0.5)).passed


def test_qc_fails_short_duration() -> None:
    result = qc_part(_part(0.1))
    assert not result.passed
    assert any("duration" in note for note in result.notes)


def test_qc_fails_clipping() -> None:
    part = AudioPart(line_id="s1", pcm=array.array("h", [32767] * 2400).tobytes(),
                     sample_rate=24000, duration_ms=100)
    result = qc_part(part)
    assert not result.passed
    assert any("clipping" in note for note in result.notes)


def test_qc_fails_silence() -> None:
    part = AudioPart(line_id="s1", pcm=b"\x00\x00" * 24000,
                     sample_rate=24000, duration_ms=1000)
    result = qc_part(part)
    assert not result.passed
    assert any("silence" in note for note in result.notes)


def test_qc_accepts_speech_with_natural_pauses() -> None:
    """Near-zero *samples* are normal in speech; only RMS dead air should fail."""
    sr = 24000
    samples = array.array("h", bytes(2 * sr))
    for i in range(sr):
        # tone, pause, tone — 33% silent frames, but no dead-air failure
        if sr // 3 <= i < 2 * sr // 3:
            continue
        samples[i] = int(32767 * 0.5 * math.sin(2 * math.pi * 220 * i / sr))
    part = AudioPart(line_id="s1", pcm=samples.tobytes(), sample_rate=sr,
                     duration_ms=1000)
    assert qc_part(part).passed


def test_qc_fails_long_silent_run() -> None:
    sr = 24000
    samples = array.array("h", bytes(2 * sr * 4))
    for i in range(sr // 2):
        samples[i] = int(32767 * 0.5 * math.sin(2 * math.pi * 220 * i / sr))
    part = AudioPart(line_id="s1", pcm=samples.tobytes(), sample_rate=sr,
                     duration_ms=4000)
    result = qc_part(part)
    assert not result.passed
    assert any("silent run" in note for note in result.notes)


def test_qc_roundtrip_without_whisper_passes() -> None:
    assert qc_roundtrip(_part(), "some text").passed


# Kokoro device selection -------------------------------------------------

def test_settings_kokoro_device(monkeypatch) -> None:
    monkeypatch.setenv("AAB_KOKORO_DEVICE", "GPU")
    assert Settings.load().kokoro_device == "gpu"
    monkeypatch.setenv("AAB_KOKORO_DEVICE", "cpu")
    assert Settings.load().kokoro_device == "cpu"
    monkeypatch.setenv("AAB_KOKORO_DEVICE", "bogus")
    assert Settings.load().kokoro_device == "auto"


class _FakeRuntime:
    def __init__(self, available: list[str], fail: bool = False) -> None:
        self.available = available
        self.fail = fail
        self.calls: list[list[str]] = []

    def get_available_providers(self) -> list[str]:
        return self.available

    def InferenceSession(self, path, providers):
        self.calls.append(providers)
        if self.fail and providers[0] == "CUDAExecutionProvider":
            raise RuntimeError("CUDA driver missing")
        return object()


def test_kokoro_auto_prefers_cuda_then_falls_back() -> None:
    gpu = _FakeRuntime(["CUDAExecutionProvider", "CPUExecutionProvider"])
    _, provider = KokoroProvider._session(gpu, Path("model.onnx"), "auto")
    assert provider == "CUDAExecutionProvider"
    assert gpu.calls == [["CUDAExecutionProvider"]]

    failing = _FakeRuntime(["CUDAExecutionProvider", "CPUExecutionProvider"], fail=True)
    _, provider = KokoroProvider._session(failing, Path("model.onnx"), "auto")
    assert provider == "CPUExecutionProvider"
    assert failing.calls == [["CUDAExecutionProvider"], ["CPUExecutionProvider"]]

    cpu_only = _FakeRuntime(["CPUExecutionProvider"])
    _, provider = KokoroProvider._session(cpu_only, Path("model.onnx"), "auto")
    assert provider == "CPUExecutionProvider"


def test_kokoro_cpu_and_gpu_force_device() -> None:
    rt = _FakeRuntime(["CUDAExecutionProvider", "CPUExecutionProvider"])
    _, provider = KokoroProvider._session(rt, Path("model.onnx"), "cpu")
    assert provider == "CPUExecutionProvider"
    _, provider = KokoroProvider._session(rt, Path("model.onnx"), "gpu")
    assert provider == "CUDAExecutionProvider"

    with pytest.raises(ProviderUnavailable, match="CUDAExecutionProvider"):
        KokoroProvider._session(_FakeRuntime(["CPUExecutionProvider"]),
                                Path("model.onnx"), "gpu")
    with pytest.raises(ProviderUnavailable, match="CUDA driver missing"):
        KokoroProvider._session(
            _FakeRuntime(["CUDAExecutionProvider", "CPUExecutionProvider"], fail=True),
            Path("model.onnx"), "gpu")
    with pytest.raises(ProviderError, match="invalid AAB_KOKORO_DEVICE"):
        KokoroProvider._session(rt, Path("model.onnx"), "tpu")


# Voice factory -----------------------------------------------------------

def test_voice_factory_is_deterministic() -> None:
    persona = {"role": "base", "speed": 1.0}
    provider = FakeProvider()
    candidates = persona_candidates(persona, provider)
    assert 1 <= len(candidates) <= 8
    assert all(c.preset_id for c in candidates)
    voice = voice_for(persona, provider, character_id="chr_1")
    assert voice.preset_id
    again = voice_for(persona, provider, character_id="chr_1")
    assert again.preset_id == voice.preset_id
    picked = pick_voice(persona, candidates, "chr_2")
    assert picked.preset_id in {c.preset_id for c in candidates}
    assert pick_voice(persona, candidates, "chr_2").preset_id == picked.preset_id


def test_persona_voices_use_provider_traits_and_are_incremental(engine) -> None:
    traits = {
        "f_voice": {"gender": "f", "accent": "us", "age": "adult", "tags": ["warm"]},
        "m_voice": {"gender": "m", "accent": "gb", "age": "adult", "tags": ["deep"]},
        "n_voice": {"gender": "unknown", "accent": "us", "tags": ["neutral"]},
    }
    presets = ["base", "f_voice", "m_voice", "n_voice"]
    with engine.begin() as conn:
        work = db.create_work(conn, title="Cast", author=None, language="en",
                              rights_basis="public_domain_us")
        db.insert_characters(conn, work["id"], [
            {"name": "Alice", "persona": {"gender_presentation": "f",
                                          "gender_confidence": 0.9, "accent_hint": "us"}},
            {"name": "Bob", "persona": {"gender_presentation": "m",
                                        "gender_confidence": 0.9, "accent_hint": "gb"}},
        ])
        first = db.ensure_voices(conn, work["id"], "test-model", presets,
                                 voice_traits=traits)
        alice_id = next(c["id"] for c in db.list_characters(conn, work["id"])
                        if c["canonical_name"] == "Alice")
        bob_id = next(c["id"] for c in db.list_characters(conn, work["id"])
                      if c["canonical_name"] == "Bob")

        carol_rows = db.insert_characters(conn, work["id"], [
            {"name": "Carol", "persona": {"gender_presentation": "f",
                                          "gender_confidence": 0.9}},
        ])
        carol_id = carol_rows[0]["id"]
        second = db.ensure_voices(conn, work["id"], "test-model", presets,
                                  voice_traits=traits)
        profiles = {p["character_id"]: p for p in db.list_voice_profiles(conn, work["id"])}

    assert profiles[alice_id]["preset_id"] == "f_voice"
    assert profiles[bob_id]["preset_id"] == "m_voice"
    assert profiles[alice_id]["id"] == first[alice_id]["id"]
    assert profiles[bob_id]["id"] == first[bob_id]["id"]
    assert profiles[carol_id]["preset_id"] == "f_voice"
    assert second[carol_id]["id"] == profiles[carol_id]["id"]


def test_reingest_refreshes_cast_persona_and_voice(engine) -> None:
    traits = {
        "f_voice": {"gender": "f", "accent": "us", "age": "adult"},
        "m_voice": {"gender": "m", "accent": "gb", "age": "adult"},
        "n_voice": {"gender": "unknown", "accent": "us", "age": "adult"},
    }
    presets = ["base", "f_voice", "m_voice", "n_voice"]
    with engine.begin() as conn:
        work = db.create_work(conn, title="Refresh", author=None, language="en",
                              rights_basis="public_domain_us")
        rows = db.insert_characters(conn, work["id"], [{
            "name": "Alice",
            "persona": {"gender_presentation": "m", "gender_confidence": 0.9,
                        "verified_by": "llm", "origin": "cast"},
        }])
        alice_id = rows[0]["id"]
        first = db.ensure_voices(conn, work["id"], "test-model", presets,
                                 voice_traits=traits)
        db.insert_characters(conn, work["id"], [{
            "name": "Alice",
            "persona": {"gender_presentation": "f", "gender_confidence": 0.9,
                        "verified_by": "llm", "origin": "cast"},
        }])
        second = db.ensure_voices(conn, work["id"], "test-model", presets,
                                  voice_traits=traits)
        row = conn.execute(
            sa.select(db.voice_profiles).where(
                db.voice_profiles.c.id == first[alice_id]["id"])
        ).mappings().first()
    assert first[alice_id]["preset_id"] == "m_voice"
    assert second[alice_id]["preset_id"] == "f_voice"
    assert second[alice_id]["revision"] == first[alice_id]["revision"] + 1
    assert row["persona"]["gender_presentation"] == "f"


def test_force_recast_reassigns_every_profile_for_the_new_engine(engine) -> None:
    with engine.begin() as conn:
        work = db.create_work(conn, title="Recast", author=None, language="en",
                              rights_basis="public_domain_us")
        rows = db.insert_characters(conn, work["id"], [{
            "name": "Alice",
            "persona": {"gender_presentation": "f", "gender_confidence": 0.9,
                        "verified_by": "llm", "origin": "manual"},
        }])
        alice_id = rows[0]["id"]
        first = db.ensure_voices(conn, work["id"], "kokoro-82m",
                                 ["af_heart", "af_bella", "am_adam"])
        alice_before = conn.execute(
            sa.select(db.voice_profiles).where(
                db.voice_profiles.c.character_id == alice_id)).mappings().first()
        assert alice_before["preset_id"] == "af_bella"

        second = db.ensure_voices(
            conn, work["id"], "supertonic-3", ["M1", "M2", "M3", "F1", "F2"],
            voice_traits={
                "M1": {"gender": "m"}, "M2": {"gender": "m"}, "M3": {"gender": "m"},
                "F1": {"gender": "f"}, "F2": {"gender": "f"},
            },
            force=True)
        alice_after = conn.execute(
            sa.select(db.voice_profiles).where(
                db.voice_profiles.c.character_id == alice_id)).mappings().first()
        base = conn.execute(sa.select(db.voice_profiles).where(
            db.voice_profiles.c.work_id == work["id"],
            db.voice_profiles.c.character_id.is_(None))).mappings().first()

    # Even a manual/locked character is recast, and only from the new engine's bank.
    assert alice_after["preset_id"] in {"F1", "F2"}
    assert alice_after["model_family"] == "supertonic-3"
    assert alice_after["revision"] == alice_before["revision"] + 1
    assert base["preset_id"] == "M1"
    assert base["model_family"] == "supertonic-3"
    assert second[alice_id]["preset_id"] == alice_after["preset_id"]
    assert first["base"]["id"] == base["id"]


def test_stale_cast_profiles_are_pruned_and_reactivated(engine) -> None:
    with engine.begin() as conn:
        work = db.create_work(conn, title="Prune", author=None, language="en",
                              rights_basis="public_domain_us")
        rows = db.insert_characters(conn, work["id"], [{"name": "Alice"}, {"name": "God"}])
        god_id = next(row["id"] for row in rows if row["name"] == "God")
        db.ensure_voices(conn, work["id"], "test-model",
                         ["base", "voice_a", "voice_b"])
        assert db.prune_stale_cast(conn, work["id"], ["Alice"]) == 1
        names = {row["canonical_name"] or "Base voice"
                 for row in db.list_voice_profiles(conn, work["id"])}
        assert names == {"Base voice", "Alice"}
        reactivated = db.insert_characters(conn, work["id"], [{"name": "God"}])
        assert reactivated[0]["id"] == god_id
        db.ensure_voices(conn, work["id"], "test-model",
                         ["base", "voice_a", "voice_b"])
        names = {row["canonical_name"] or "Base voice"
                 for row in db.list_voice_profiles(conn, work["id"])}
        assert names == {"Base voice", "Alice", "God"}


def test_base_preset_is_reserved_from_characters(engine) -> None:
    traits = {
        "base": {"gender": "unknown", "accent": "us", "tags": []},
        "m_gb": {"gender": "m", "accent": "gb", "tags": ["warm"]},
        "m_us": {"gender": "m", "accent": "us", "tags": ["warm"]},
    }
    presets = ["base", "m_gb", "m_us"]
    with engine.begin() as conn:
        work = db.create_work(conn, title="Reserve", author=None, language="en",
                              rights_basis="public_domain_us")
        db.insert_characters(conn, work["id"], [{
            "name": "Bob",
            "persona": {"gender_presentation": "m", "gender_confidence": 0.9,
                        "accent_hint": "gb"},
        }])
        db.ensure_voices(conn, work["id"], "test-model", presets, voice_traits=traits)
        profiles = db.list_voice_profiles(conn, work["id"])
    base = next(p for p in profiles if p["character_id"] is None)
    bob = next(p for p in profiles if p["character_id"] is not None)
    assert base["preset_id"] == "base"
    assert bob["preset_id"] != base["preset_id"]
    assert bob["preset_id"].startswith("m_")


def test_exhausted_bank_prefers_least_used_preset() -> None:
    traits = {
        "f_one": {"gender": "f", "accent": "us", "tags": []},
        "f_two": {"gender": "f", "accent": "us", "tags": []},
    }
    persona = {"gender_presentation": "f", "gender_confidence": 0.9}
    preset, reused = db.pick_voice_preset(
        persona, ["f_one", "f_two"], "chr_1", traits, {"f_one": 5, "f_two": 1})
    assert preset == "f_two"
    assert reused is True


def test_only_llm_gender_hard_blocks_opposite_voice() -> None:
    trait = {"gender": "f", "accent": "us", "tags": []}
    verified = {"gender_presentation": "m", "gender_confidence": 0.9,
                "gender_source": "llm"}
    assert db._preset_score(verified, trait, "chr_1", "f_voice") is None
    # Deterministic text cues are a hint only — on dual-POV prose they are too noisy.
    heuristic = {**verified, "gender_source": "heuristic"}
    assert db._preset_score(heuristic, trait, "chr_1", "f_voice") is not None
    low_confidence = {**verified, "gender_confidence": 0.4}
    assert db._preset_score(low_confidence, trait, "chr_1", "f_voice") is not None
    unknown = {"gender_presentation": "unknown", "gender_confidence": 0.9,
               "gender_source": "llm"}
    assert db._preset_score(unknown, trait, "chr_1", "f_voice") is not None


def test_same_gender_voice_is_reused_before_an_opposite_voice() -> None:
    traits = {
        "f_taken": {"gender": "f", "accent": "us", "tags": []},
        "m_free": {"gender": "m", "accent": "us", "tags": []},
    }
    persona = {"gender_presentation": "f", "gender_confidence": 0.9,
               "gender_source": "llm"}
    preset, reused = db.pick_voice_preset(
        persona, ["f_taken", "m_free"], "chr_1", traits, {"f_taken": 4})
    assert preset == "f_taken"
    assert reused is True


def test_persona_voices_fall_back_to_rotation_without_traits(engine) -> None:
    traits = {}
    presets = ["base", "voice_a", "voice_b"]
    with engine.begin() as conn:
        work = db.create_work(conn, title="Rotation", author=None, language="en",
                              rights_basis="public_domain_us")
        db.insert_characters(conn, work["id"], [
            {"name": "Alice"}, {"name": "Bob"},
        ])
        db.ensure_voices(conn, work["id"], "test-model", presets, voice_traits=traits)
        presets_by_name = {
            row["canonical_name"]: row["preset_id"]
            for row in db.list_voice_profiles(conn, work["id"])
        }
    assert len(set(presets_by_name.values())) == len(presets_by_name)


# Provider router ---------------------------------------------------------

def test_provider_chain_default_is_fake(settings) -> None:
    chain = build_provider_chain(settings)
    assert chain
    assert chain[0].model_id == "fake-formant"


def test_provider_chain_auto_prefers_a_real_engine_but_falls_back(
        monkeypatch, settings) -> None:
    """`auto` takes the first engine that starts, and still builds without one."""
    monkeypatch.setenv("AAB_PROVIDER_CHAIN", "auto")
    # No real engine can start here: the chain must still end in the fake instead of
    # failing (and must not reach for a model download).
    monkeypatch.setattr("aab_providers.supertonic3.Supertonic3Provider", _BoomProvider)
    monkeypatch.setattr("aab_providers.kokoro.KokoroProvider", _BoomProvider)
    chain = build_provider_chain(settings)
    assert chain
    assert chain[0].is_fake

    # A real engine that can start is preferred over the fake.
    monkeypatch.setattr("aab_providers.supertonic3.Supertonic3Provider", _WorkingReal)
    chain = build_provider_chain(settings)
    assert chain and not chain[0].is_fake


def test_provider_router_synthesize_and_health() -> None:
    provider = ProviderRouter([FakeProvider()])
    assert len(provider) == 1
    assert provider.model_id == "fake-formant"
    parts = provider.synthesize(
        [TTSLine(line_id="s1", text="Hello world.", seed=1)],
        Voice(preset_id="base_warm", revision=1))
    assert len(parts) == 1
    assert provider.health()[0]["model_id"] == "fake-formant"


class _FailingReal(FakeProvider):
    """A real engine that fails, forcing the router to consider the rest of the chain."""

    is_fake = False
    id = "supertonic3"
    model_id = "supertonic-3"
    model_version = "3"

    def synthesize(self, lines, voice):
        raise ProviderError("synthetic failure")


class _WorkingReal(FakeProvider):
    """A second real engine that succeeds, for fallback-provenance tests."""

    is_fake = False
    id = "kokoro"
    model_id = "kokoro-82m"
    model_version = "1"

    def __init__(self, settings=None, **_options) -> None:
        # The chain builder passes device/model_dir/steps to real engines.
        super().__init__(settings)


class _BoomProvider:
    def __init__(self, *args, **kwargs):
        raise ProviderUnavailable("model is not installed")


def _line(text: str = "Hello world.") -> TTSLine:
    return TTSLine(line_id="s1", text=text, seed=1)


def _voice() -> Voice:
    return Voice(preset_id="base_warm", revision=1)


def test_fake_fallback_is_blocked_after_a_real_failure() -> None:
    router = ProviderRouter([_FailingReal(), FakeProvider()])
    with pytest.raises(FakeFallbackBlocked) as info:
        router.synthesize([_line()], _voice())
    assert info.value.detail["to"]["fake"] is True
    assert info.value.detail["reason"]["code"] == "unknown"


def test_fake_fallback_can_be_enabled_explicitly() -> None:
    router = ProviderRouter([_FailingReal(), FakeProvider()],
                            allow_fake_fallback=True)
    outcome = router.synthesize_with_meta([_line()], _voice())
    assert outcome.fake and outcome.fallback_used
    assert outcome.model_id == "fake-formant"
    assert outcome.attempts[0].error_code == "unknown"


def test_real_fallback_records_the_actual_provider() -> None:
    router = ProviderRouter([_FailingReal(), _WorkingReal()])
    outcome = router.synthesize_with_meta([_line()], _voice())
    assert not outcome.fake and outcome.fallback_used
    assert outcome.model_id == "kokoro-82m"
    assert len(outcome.attempts) == 1


def test_blocked_fake_still_tries_a_later_real_engine() -> None:
    router = ProviderRouter([_FailingReal(), FakeProvider(), _WorkingReal()])
    outcome = router.synthesize_with_meta([_line()], _voice())
    assert outcome.model_id == "kokoro-82m"
    assert not outcome.fake


class _PickyReal(_WorkingReal):
    def validate_text(self, text: str) -> list[str]:
        return ["marker"] if "?" in text else []


def test_router_validates_with_the_first_engine_that_can() -> None:
    # FakeProvider has no validator, so the check reaches the real engine.
    router = ProviderRouter([FakeProvider(), _PickyReal()])
    assert router.validate_text("Hello.") == []
    assert router.validate_text("Bad ? line.") == ["marker"]
    # A chain with no validator at all accepts the line.
    assert ProviderRouter([FakeProvider()]).validate_text("Hello.") == []


def test_configured_real_provider_fails_closed(monkeypatch, settings) -> None:
    monkeypatch.setenv("AAB_PROVIDER_CHAIN", "supertonic3")
    monkeypatch.setattr("aab_providers.supertonic3.Supertonic3Provider",
                        _BoomProvider)
    with pytest.raises(ProviderUnavailable, match="fake fallback is disabled"):
        build_provider_chain(settings)


def test_auto_provider_still_degrades_to_fake(monkeypatch, settings) -> None:
    monkeypatch.setenv("AAB_PROVIDER_CHAIN", "auto")
    monkeypatch.setattr("aab_providers.supertonic3.Supertonic3Provider",
                        _BoomProvider)
    monkeypatch.setattr("aab_providers.kokoro.KokoroProvider", _BoomProvider)
    chain = build_provider_chain(settings)
    assert chain and chain[0].is_fake


def test_fake_fallback_override_restores_degradation(monkeypatch, settings) -> None:
    monkeypatch.setenv("AAB_PROVIDER_CHAIN", "supertonic3")
    monkeypatch.setenv("AAB_ALLOW_FAKE_FALLBACK", "1")
    monkeypatch.setattr("aab_providers.supertonic3.Supertonic3Provider",
                        _BoomProvider)
    chain = build_provider_chain(Settings.load())
    assert chain and chain[0].is_fake


class _EnglishOnlyProvider(FakeProvider):
    """A real engine whose capability probe says it only speaks English."""

    is_fake = False

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps["languages"] = ["en"]
        return caps

    def synthesize(self, lines, voice):
        if any(line.lang != "en" for line in lines):
            raise UnsupportedLanguage("english-only engine")
        return super().synthesize(lines, voice)


def test_fake_fallback_never_claims_language_support() -> None:
    # A fake-only chain is the offline/test escape hatch and allows anything.
    assert supported_languages(FakeProvider()) is None
    require_supported_languages(FakeProvider(), ["hi", "sa"])

    # A fake appended to a real chain must not make unsupported languages pass.
    router = ProviderRouter([_EnglishOnlyProvider(), FakeProvider()])
    assert supported_languages(router) == {"en"}
    assert unsupported_languages(router, ["en", "hi"]) == ["hi"]
    with pytest.raises(UnsupportedLanguage, match="'hi'"):
        require_supported_languages(router, ["hi"])
    require_supported_languages(router, ["en"])

    # The router itself must not fall through to the fake voice for that language.
    with pytest.raises(UnsupportedLanguage, match="'hi'"):
        router.synthesize([TTSLine(line_id="s1", text="नमस्ते", lang="hi")],
                          Voice(preset_id="base_warm", revision=1))
    # A fake-only chain remains usable for offline development and tests.
    assert ProviderRouter([FakeProvider()]).synthesize(
        [TTSLine(line_id="s1", text="नमस्ते", lang="hi")],
        Voice(preset_id="base_warm", revision=1))


# Worker observability integration ---------------------------------------

def _prepare_chapter(engine, settings, tmp_path, text: str) -> dict:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    from test_pipeline import seed_book

    source = tmp_path / "tts-observability.txt"
    source.write_text(text)
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        return db.list_chapters(conn, seeded["work"]["id"])[0]


def test_invalid_text_fails_job_without_cached_audio(engine, settings, tmp_path,
                                                     monkeypatch) -> None:
    from aab_jobs import drain
    from services.worker.worker.jobs import tts as tts_job
    from services.worker.worker.main import HANDLERS
    from test_pipeline import render_chapter

    class Picky(FakeProvider):
        is_fake = False
        id = "supertonic3"
        model_id = "supertonic-3"
        model_version = "3"

        def validate_text(self, text: str) -> list[str]:
            return ["marker"] if "?" in text else []

    chapter = _prepare_chapter(
        engine, settings, tmp_path, "Chapter One\n\nHello world.\n\nBad ? line.\n")
    monkeypatch.setattr(tts_job, "get_provider",
                        lambda *_args, **_kwargs: Picky())
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()
        events = db.job_timeline(conn, job["id"])
        renders = conn.execute(
            sa.select(sa.func.count()).select_from(db.audio_renders)).scalar_one()
    assert job["state"] == "failed"
    assert job["error"]["code"] == "invalid_text"
    assert any(event["event"] == "tts.text_invalid" for event in events)
    failed = next(event for event in events if event["event"] == "failed")
    assert failed["detail"]["code"] == "invalid_text"
    assert "segment_id" in failed["detail"]
    assert int(renders) == 0


def test_worker_records_the_engine_that_actually_spoke(engine, settings, tmp_path,
                                                       monkeypatch) -> None:
    from aab_jobs import drain
    from services.worker.worker.jobs import tts as tts_job
    from services.worker.worker.main import HANDLERS
    from test_pipeline import render_chapter

    class Failing(FakeProvider):
        is_fake = False
        id = "supertonic3"
        model_id = "supertonic-3"
        model_version = "3"

        def synthesize(self, lines, voice):
            raise ProviderError("synthetic failure")

    class Working(FakeProvider):
        is_fake = False
        id = "kokoro"
        model_id = "kokoro-82m"
        model_version = "1"

    chapter = _prepare_chapter(
        engine, settings, tmp_path, "Chapter One\n\nHello world.\n\nAnother line.\n")
    router = ProviderRouter([Failing(), Working()])
    monkeypatch.setattr(tts_job, "get_provider",
                        lambda *_args, **_kwargs: router)
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()
        events = db.job_timeline(conn, job["id"])
        models = {row["model_id"] for row in conn.execute(
            sa.select(db.audio_renders.c.model_id)).mappings()}
    assert job["state"] == "succeeded", job["error"]
    fallback = next(event for event in events
                    if event["event"] == "provider_fallback")
    assert fallback["detail"]["from"]["model_id"] == "supertonic-3"
    assert fallback["detail"]["to"]["model_id"] == "kokoro-82m"
    assert fallback["detail"]["to"]["fake"] is False
    summary = next(event for event in events
                   if event["event"] == "tts.render_summary")
    assert summary["detail"]["fallbacks"] == 1
    assert summary["detail"]["fake_segments"] == 0
    assert "kokoro-82m" in models


@pytest.mark.skipif(shutil.which("ffmpeg") is None,
                    reason="mixed-rate mastering needs ffmpeg")
def test_worker_reports_mixed_master_rates(engine, settings, tmp_path,
                                           monkeypatch) -> None:
    from aab_jobs import drain
    from services.worker.worker.jobs import tts as tts_job
    from services.worker.worker.main import HANDLERS
    from test_pipeline import render_chapter

    class HighRate(FakeProvider):
        """A real engine whose output rate differs from the silent heading."""

        is_fake = False
        id = "supertonic3"
        model_id = "supertonic-3"
        model_version = "3"
        sample_rate = 44100

    # A silent heading is written at 24 kHz; the real engine below emits 44.1 kHz.
    chapter = _prepare_chapter(
        engine, settings, tmp_path,
        "# [ 1 ]\n\nHello world.\n\nAnother line.\n")
    monkeypatch.setattr(tts_job, "get_provider",
                        lambda *_args, **_kwargs: HighRate())
    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()
        events = db.job_timeline(conn, job["id"])
    assert job["state"] == "succeeded", job["error"]
    master = next(event for event in events if event["event"] == "audio.master")
    assert master["detail"]["mixed"] is True
    assert master["detail"]["rates"]["24000"] >= 1
    assert master["detail"]["rates"]["44100"] >= 1
    assert master["detail"]["normalized"] == master["detail"]["rates"]["44100"]




def test_tts_preflight_stops_before_synthesis(engine, settings, tmp_path,
                                              monkeypatch) -> None:
    from aab_jobs import drain
    from services.worker.worker.jobs import tts as tts_job
    from services.worker.worker.main import HANDLERS
    from test_pipeline import HINDI, render_chapter, seed_book

    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
    render_chapter(engine, settings, chapter)
    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()
        render_set_id = job["target_id"]

    monkeypatch.setattr(tts_job, "get_provider",
                        lambda *args, **kwargs: _EnglishOnlyProvider())
    with pytest.raises(UnsupportedLanguage, match="'hi'"):
        tts_job.handle(engine, dict(job), settings)

    with engine.connect() as conn:
        renders = int(conn.execute(
            sa.select(sa.func.count()).select_from(db.audio_renders)).scalar_one())
        render_set = db.get_render_set(conn, render_set_id)
    assert renders == 0
    assert render_set["status"] == "failed"


def test_render_relabels_legacy_segments_from_the_text(engine, settings,
                                                       tmp_path) -> None:
    """Books ingested before text detection keep wrong rows; a render heals them."""
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    from test_pipeline import HINDI, render_chapter, seed_book

    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)
    with engine.begin() as conn:
        # Simulate a book stored before detection: every language is the wrong "en".
        conn.execute(sa.update(db.works).values(language="en"))
        conn.execute(sa.update(db.revisions).values(language="en"))
        conn.execute(sa.update(db.narration_segments).values(language="en"))
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]

    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
        render_sets = conn.execute(sa.select(db.render_sets)).mappings().all()
    assert {segment["language"] for segment in segments} == {"hi"}
    assert any(row["status"] == "ready" for row in render_sets)


def test_render_cleans_ocr_furniture_and_skips_unreadable_segments(
        engine, settings, tmp_path) -> None:
    """A legacy scanned book heals its text, language and stale render keys."""
    from aab_jobs import drain
    from aab_tts import speakable
    from services.worker.worker.main import HANDLERS
    from test_pipeline import HINDI, render_chapter, seed_book

    watermark = "CC-0. Nanaji Deshmukh Library, BJP, Jammu. Digitized by eGangotri"

    def segment(text: str, language: str = "hi") -> dict:
        return {"kind": "narration", "text": text, "phon": speakable(text),
                "language": language, "speaker_kind": "unattributed",
                "emotion": "neutral", "intensity": 1, "pace": "normal",
                "style": "plain", "source": "rules", "confidence": 1.0,
                "gap_after_ms": 80}

    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, settings, source)
    drain(engine, settings.worker_id, HANDLERS, settings)

    body = "वह बोला कि यह बात सच है गुनाहों का देवता : ।!"
    latin = "Thirty-third Edition : 1999 Price : Rs. 100.00"
    with engine.begin() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
        old_ids = sa.select(db.narration_segments.c.id).where(
            db.narration_segments.c.chapter_id == chapter["id"])
        conn.execute(sa.delete(db.performance_directives).where(
            db.performance_directives.c.segment_id.in_(old_ids)))
        conn.execute(sa.delete(db.narration_segments).where(
            db.narration_segments.c.chapter_id == chapter["id"]))
        db.insert_segments(conn, seeded["revision"]["id"], chapter["id"], [
            segment(watermark), segment(watermark), segment(watermark),
            segment("गुनाहों का देवता : 9"),
            segment("]0 : गुनाहों का देवता"),
            segment("76 : गुनाहों का देवता"),
            segment(body), segment(latin), segment("|”"),
        ])

    render_chapter(engine, settings, chapter)
    drain(engine, settings.worker_id, HANDLERS, settings)

    with engine.connect() as conn:
        segments = db.chapter_segments(conn, chapter["id"])
        render_set = conn.execute(sa.select(db.render_sets)).mappings().one()

    assert [segment["text"] for segment in segments] == [
        "", "", "", "", "", "", "वह बोला कि यह बात सच है", latin, ""]
    assert segments[7]["language"] == "en"
    # Everything was rendered: unreadable rows are silence, not a provider call.
    assert render_set["status"] == "ready"
    assert render_set["progress"] == render_set["total"] == len(segments)


def test_worker_marks_qc_status(settings, engine) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS

    client = TestClient(create_app(settings))
    r = client.post("/api/v1/books",
                    files={"file": ("sample.txt", SAMPLE.read_bytes())})
    assert r.status_code == 201
    book_id = r.json()["book_id"]

    drain(engine, settings.worker_id, HANDLERS, settings)
    chapter_id = client.get(f"/api/v1/books/{book_id}").json()["chapters"][0]["id"]

    r = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, settings)

    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio").json()
    assert manifest["complete"]
    assert all(s["qc_status"] == "passed" for s in manifest["segments"])

    with engine.connect() as conn:
        rows = db.chapter_segments(conn, chapter_id)
    assert rows and all(row["attribution_state"] for row in rows)


# Phase 7: multilingual voice pick (stub), cloning off by default


def test_voice_for_language_stub() -> None:
    provider = FakeProvider()
    base = voice_for({"role": "base"}, provider, character_id="chr_1")
    spanish = voice_for({"role": "base"}, provider, character_id="chr_1",
                        language="es")
    assert base.preset_id and spanish.preset_id
    # Deterministic: same (persona, character, language) picks the same voice.
    assert voice_for({"role": "base"}, provider, character_id="chr_1",
                     language="es").preset_id == spanish.preset_id
    # Without a language, the historical pick is unchanged.
    assert voice_for({"role": "base"}, provider, character_id="chr_1").preset_id == base.preset_id


class _LanguageBankProvider(FakeProvider):
    presets = ["en_f", "en_m", "es_f", "es_m"]

    def voice_traits(self) -> dict[str, dict]:
        return {
            "en_f": {"gender": "f", "languages": ["en"]},
            "en_m": {"gender": "m", "languages": ["en"]},
            "es_f": {"gender": "f", "languages": ["es"]},
            "es_m": {"gender": "m", "languages": ["es"]},
        }


def test_language_bank_filters_voice_candidates() -> None:
    provider = _LanguageBankProvider()
    spanish = voice_for({"role": "base"}, provider, character_id="chr_1",
                        language="es")
    english = voice_for({"role": "base"}, provider, character_id="chr_1",
                        language="en")
    assert spanish.preset_id in {"es_f", "es_m"}
    assert english.preset_id in {"en_f", "en_m"}
    assert {candidate.preset_id for candidate in
            persona_candidates({"language": "es"}, provider)} <= {"es_f", "es_m"}
    # A bank with no match keeps the full bank rather than failing.
    assert presets_for_language(["en_f"], {"en_f": {"languages": ["en"]}}, "es") == \
        ["en_f"]


def test_ensure_voices_uses_the_book_language_bank(engine) -> None:
    provider = _LanguageBankProvider()
    traits = provider.voice_traits()
    with engine.begin() as conn:
        work = db.create_work(conn, title="Don Quijote", author=None, language="es",
                              rights_basis="public_domain_us")
        db.insert_characters(conn, work["id"], [
            {"name": "Alonso", "persona": {"gender_presentation": "m",
                                           "gender_confidence": 0.9}},
            {"name": "Sancha", "persona": {"gender_presentation": "f",
                                           "gender_confidence": 0.9}},
        ])
        db.ensure_voices(conn, work["id"], provider.model_id, provider.presets,
                         voice_traits=traits, language="es")
        profiles = db.list_voice_profiles(conn, work["id"])

    assert {profile["preset_id"] for profile in profiles} <= {"es_f", "es_m"}
    assert next(profile for profile in profiles
                if profile["character_id"] is None)["preset_id"] in {"es_f", "es_m"}


def test_multilingual_flag_renders(settings, engine) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS

    client = TestClient(create_app(settings))
    r = client.post("/api/v1/books", files={"file": ("sample.txt", SAMPLE.read_bytes())})
    assert r.status_code == 201
    book_id = r.json()["book_id"]
    drain(engine, settings.worker_id, HANDLERS, settings)
    chapter_id = client.get(f"/api/v1/books/{book_id}").json()["chapters"][0]["id"]

    with engine.begin() as conn:
        db.set_flag(conn, key="multilingual_enabled", value=True)
    r = client.post(f"/api/v1/chapters/{chapter_id}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, settings)
    manifest = client.get(f"/api/v1/chapters/{chapter_id}/audio").json()
    assert manifest["complete"]


def test_cloning_off_by_default(settings, engine) -> None:
    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS

    client = TestClient(create_app(settings))
    r = client.post("/api/v1/books", files={"file": ("sample.txt", SAMPLE.read_bytes())})
    assert r.status_code == 201
    book_id = r.json()["book_id"]
    drain(engine, settings.worker_id, HANDLERS, settings)
    chapters = client.get(f"/api/v1/books/{book_id}").json()["chapters"]
    assert len(chapters) >= 2

    with engine.begin() as conn:
        assert db.get_flag_value(conn, "cloning_enabled") is None  # off by default
        profiles = db.list_voice_profiles(conn, book_id)
        base_id = next(p["id"] for p in profiles if p["character_id"] is None)
        conn.execute(sa.update(db.voice_profiles)
                     .where(db.voice_profiles.c.id == base_id)
                     .values(source_type="clone"))

    # Off: a clone-sourced profile renders via the base voice fallback.
    r = client.post(f"/api/v1/chapters/{chapters[0]['id']}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, settings)
    assert client.get(f"/api/v1/chapters/{chapters[0]['id']}/audio").json()["complete"]

    # On: the clone profile is used (renders complete here too — the bank is shared).
    with engine.begin() as conn:
        db.set_flag(conn, key="cloning_enabled", value=True)
    r = client.post(f"/api/v1/chapters/{chapters[1]['id']}/audio")
    assert r.status_code == 202
    drain(engine, settings.worker_id, HANDLERS, settings)
    assert client.get(f"/api/v1/chapters/{chapters[1]['id']}/audio").json()["complete"]


def test_release_providers_unloads_cached_tts_models(settings) -> None:
    """Idle roll-down must free the model and transparently rebuild it on demand."""
    from services.worker.worker.jobs import common

    common._cache.clear()
    first = common.get_provider(settings)
    assert common.providers_loaded() == 1
    assert common.release_providers() == 1
    assert common.providers_loaded() == 0
    # The next TTS job gets a fresh provider instead of a closed one.
    second = common.get_provider(settings)
    assert second is not first
    common.release_providers()


def test_worker_releases_and_reacquires_tts_around_local_ollama_handoff(
        engine, settings, tmp_path, monkeypatch) -> None:
    """handle() reloads TTS only after the local Ollama model unloads and memory checks."""
    from types import SimpleNamespace

    import aab_llm.ollama as ollama_module
    from services.worker.worker.jobs import common, memory_handoff
    from services.worker.worker.jobs import tts as tts_job
    from test_pipeline import render_chapter

    chapter = _prepare_chapter(
        engine, settings, tmp_path, "Chapter One\n\nHello world.\n\nAnother line.\n")
    render_set_id = render_chapter(engine, settings, chapter)
    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()

    class CountingFake(FakeProvider):
        def __init__(self) -> None:
            self.synthesized = 0

        def synthesize(self, lines, voice):
            self.synthesized += len(lines)
            return super().synthesize(lines, voice)

    providers: list[CountingFake] = []

    def fake_get_provider(*args, **kwargs):
        provider = CountingFake()
        providers.append(provider)
        return provider

    calls = {"release": 0, "unload": []}

    def fake_release() -> int:
        calls["release"] += 1
        return 1

    def fake_unload(base_url, model, timeout=120.0) -> bool:
        calls["unload"].append((base_url, model, timeout))
        return True

    local_ollama = SimpleNamespace(id="ollama", base_url="http://127.0.0.1:11435",
                                   model="qwen3.5:4b-UD-Q3_K_XL")

    def fake_attribute(engine, settings, chapter, work, *, handoff=None):
        assert handoff is not None
        handoff.before_call(local_ollama)

    monkeypatch.setattr(tts_job, "get_provider", fake_get_provider)
    monkeypatch.setattr(tts_job, "_attribute_chapter", fake_attribute)
    monkeypatch.setattr(common, "release_providers", fake_release)
    monkeypatch.setattr(ollama_module, "unload_model", fake_unload)
    monkeypatch.setattr(memory_handoff, "_read_worker_rss_bytes",
                        lambda: 100 * 1024 * 1024)
    monkeypatch.setattr(memory_handoff, "_read_available_bytes",
                        lambda: 900 * 1024 * 1024)

    tts_job.handle(engine, dict(job), settings)

    assert len(providers) == 2
    assert providers[0].synthesized == 0
    assert providers[1].synthesized > 0
    assert calls["release"] == 1
    assert calls["unload"] == [("http://127.0.0.1:11435",
                                "qwen3.5:4b-UD-Q3_K_XL", 120.0)]
    with engine.connect() as conn:
        render_set = db.get_render_set(conn, render_set_id)
    assert render_set["status"] == "ready"


def test_worker_refuses_tts_reload_when_handoff_memory_is_unsafe(
        engine, settings, tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    import aab_llm.ollama as ollama_module
    from services.worker.worker.jobs import common, memory_handoff
    from services.worker.worker.jobs import tts as tts_job
    from test_pipeline import render_chapter

    chapter = _prepare_chapter(
        engine, settings, tmp_path, "Chapter One\n\nHello world.\n\nAnother line.\n")
    render_set_id = render_chapter(engine, settings, chapter)
    with engine.connect() as conn:
        job = conn.execute(
            sa.select(db.jobs).where(db.jobs.c.kind == "tts.chapter")
        ).mappings().one()

    providers: list[FakeProvider] = []

    def fake_get_provider(*args, **kwargs):
        provider = FakeProvider()
        providers.append(provider)
        return provider

    unloaded: list[tuple[str, str]] = []

    def fake_unload(base_url, model, timeout=120.0) -> bool:
        unloaded.append((base_url, model))
        return True

    local_ollama = SimpleNamespace(id="ollama", base_url="http://127.0.0.1:11435",
                                   model="qwen3.5:4b-UD-Q3_K_XL")

    def fake_attribute(engine, settings, chapter, work, *, handoff=None):
        assert handoff is not None
        handoff.before_call(local_ollama)

    monkeypatch.setattr(tts_job, "get_provider", fake_get_provider)
    monkeypatch.setattr(tts_job, "_attribute_chapter", fake_attribute)
    monkeypatch.setattr(common, "release_providers", lambda: 1)
    monkeypatch.setattr(ollama_module, "unload_model", fake_unload)
    monkeypatch.setattr(memory_handoff, "_read_worker_rss_bytes",
                        lambda: 2000 * 1024 * 1024)
    monkeypatch.setattr(memory_handoff, "_read_available_bytes",
                        lambda: 900 * 1024 * 1024)

    with pytest.raises(RuntimeError, match="worker memory unsafe"):
        tts_job.handle(engine, dict(job), settings)

    assert len(providers) == 1
    assert unloaded == [("http://127.0.0.1:11435", "qwen3.5:4b-UD-Q3_K_XL")]
    with engine.connect() as conn:
        renders = int(conn.execute(
            sa.select(sa.func.count()).select_from(db.audio_renders)).scalar_one())
        render_set = db.get_render_set(conn, render_set_id)
    assert renders == 0
    assert render_set["status"] != "ready"


def test_idle_roll_down_releases_once_per_idle_period(settings, monkeypatch) -> None:
    """The 5-minute timer must unload once per idle period, not after every request."""
    import time
    from dataclasses import replace

    from services.worker.worker import main as worker_main

    calls: list[int] = []
    monkeypatch.setattr(worker_main, "release_providers",
                        lambda: calls.append(1) or 1)
    monkeypatch.setattr(worker_main, "_tts_released", False)
    monkeypatch.setattr(worker_main, "_tts_idle_since", time.monotonic() - 1000)
    tuned = replace(settings, worker_idle_unload_seconds=300)

    assert worker_main._roll_down(tuned, allow_exit=True) is False
    assert calls == [1]
    # Still idle, but already released: no repeated unload churn.
    assert worker_main._roll_down(tuned, allow_exit=True) is False
    assert calls == [1]

    exiting = replace(settings, worker_idle_exit_seconds=1)
    assert worker_main._roll_down(exiting, allow_exit=True) is True
    # Never exits while jobs ran: only an empty queue may trigger the restart.
    assert worker_main._roll_down(exiting, allow_exit=False) is False

    # Any TTS activity restarts the idle window.
    worker_main._mark_tts_activity()
    assert worker_main._roll_down(tuned, allow_exit=True) is False


def test_render_prunes_segment_audio_after_master(engine, settings, tmp_path) -> None:
    """Pruned segments keep the master and manifest; rows and files go together."""
    import json
    from dataclasses import replace

    from aab_jobs import drain
    from services.worker.worker.main import HANDLERS
    from test_pipeline import HINDI, render_chapter, seed_book

    tuned = replace(settings, prune_segments_after_master=True)
    source = tmp_path / "hindi.txt"
    source.write_text(HINDI)
    seeded = seed_book(engine, tuned, source)
    drain(engine, tuned.worker_id, HANDLERS, tuned)
    with engine.connect() as conn:
        chapter = db.list_chapters(conn, seeded["work"]["id"])[0]
    render_chapter(engine, tuned, chapter)
    drain(engine, tuned.worker_id, HANDLERS, tuned)

    with engine.connect() as conn:
        assert int(conn.execute(
            sa.select(sa.func.count()).select_from(db.audio_renders)).scalar_one()) == 0
        assert int(conn.execute(
            sa.select(sa.func.count()).select_from(db.assets)
            .where(db.assets.c.kind == "audio_segment")).scalar_one()) == 0
        render_set = conn.execute(sa.select(db.render_sets)).mappings().one()

    assert render_set["status"] == "ready"
    manifest = json.loads(
        (tuned.media_dir / render_set["manifest_path"]).read_text())
    assert manifest["master_url"]
    master = tuned.media_dir / manifest["master_url"].removeprefix("/media/")
    assert master.exists()
    # Segment WAVs are gone; the chapter master is the listening unit.
    assert not list((tuned.media_dir / "segments").rglob("*.wav"))


def test_base_voice_follows_the_narrator_gender(engine) -> None:
    traits = {f"M{index}": {"gender": "m"} for index in range(1, 4)}
    traits.update({f"F{index}": {"gender": "f"} for index in range(1, 4)})
    presets = ["M1", "M2", "M3", "F1", "F2", "F3"]
    with engine.begin() as conn:
        work = db.create_work(conn, title="Narrator", author=None, language="en",
                              rights_basis="public_domain_us")
        db.insert_characters(conn, work["id"], [
            {"name": "Alice", "role": "protagonist",
             "persona": {"gender_presentation": "f", "gender_confidence": 0.9,
                         "gender_source": "llm", "verified_by": "llm"}},
            {"name": "Bob",
             "persona": {"gender_presentation": "m", "gender_confidence": 0.9,
                         "gender_source": "llm", "verified_by": "llm"}},
            {"name": "Mystery", "persona": {"gender_presentation": "unknown"}},
        ])
        db.ensure_voices(conn, work["id"], "test-model", presets, voice_traits=traits)
        profiles = db.list_voice_profiles(conn, work["id"])
    base = next(profile for profile in profiles if profile["character_id"] is None)
    assert base["preset_id"] == "F1"
    assert base["persona"]["gender_presentation"] == "f"
    mystery = next(profile for profile in profiles
                   if profile["canonical_name"] == "Mystery")
    # Unknown gender stays inside the base voice's gender, never an arbitrary opposite.
    assert traits[mystery["preset_id"]]["gender"] == "f"
