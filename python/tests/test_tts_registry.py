"""Dynamic TTS: registry, device selection, Supertonic 3 provider, admin plane."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import aab_db as db
from aab_providers import ProviderUnavailable, TTSLine, Voice, build_provider
from aab_providers.device import (CPU_PROVIDER, normalize_device, ort_providers_for,
                                  resolve_device)
from aab_providers.kokoro import KokoroProvider, _voice_for_language
from aab_providers.supertonic3 import Supertonic3Provider
from aab_tts import registry as tts_registry
from services.api.app import create_app


# ---------------------------------------------------------------- device
def test_device_resolution_prefers_gpu_when_usable(monkeypatch):
    import aab_providers.device as device_mod

    monkeypatch.setattr(device_mod, "available_ort_providers",
                        lambda: [CPU_PROVIDER, "CUDAExecutionProvider"])
    monkeypatch.setattr(device_mod, "gpu_hardware_present", lambda: True)
    assert resolve_device(None) == "gpu"
    assert resolve_device("auto") == "gpu"
    assert resolve_device("cpu") == "cpu"
    assert resolve_device("gpu") == "gpu"

    # Provider registered but no device exposed (GPU image without `--gpus`): gpu -> CPU.
    monkeypatch.setattr(device_mod, "gpu_hardware_present", lambda: False)
    assert resolve_device("auto") == "cpu"
    assert resolve_device("gpu") == "cpu"        # falls back instead of failing sessions
    with pytest.raises(RuntimeError):
        resolve_device("gpu", strict=True)

    monkeypatch.setattr(device_mod, "available_ort_providers", lambda: [CPU_PROVIDER])
    assert resolve_device("auto") == "cpu"       # no GPU provider -> CPU
    assert resolve_device("gpu") == "cpu"        # no GPU -> CPU fallback
    assert resolve_device(None) == "cpu"         # unset prefers GPU but falls back

    assert normalize_device("CUDA") == "gpu"
    assert normalize_device("") == "auto"
    with pytest.raises(ValueError):
        normalize_device("tpu")


def test_api_role_never_resolves_gpu(monkeypatch):
    import aab_providers.device as device_mod

    monkeypatch.setenv("AAB_ROLE", "api")
    monkeypatch.setattr(device_mod, "available_ort_providers",
                        lambda: [CPU_PROVIDER, "CUDAExecutionProvider"])
    monkeypatch.setattr(device_mod, "gpu_hardware_present", lambda: True)
    # The API never renders; a shared admin device=gpu must not make it load a GPU.
    assert resolve_device("gpu") == "cpu"
    assert resolve_device("auto") == "cpu"


def test_ort_provider_order_and_fallback(monkeypatch):
    import aab_providers.device as device_mod

    monkeypatch.setattr(device_mod, "available_ort_providers",
                        lambda: [CPU_PROVIDER, "CUDAExecutionProvider"])
    assert ort_providers_for("gpu")[0] == "CUDAExecutionProvider"
    assert ort_providers_for("gpu")[-1] == CPU_PROVIDER
    assert ort_providers_for("cpu") == [CPU_PROVIDER]

    # TensorRT is advertised by onnxruntime-gpu but needs external libs: never auto-pick it.
    monkeypatch.setattr(device_mod, "available_ort_providers",
                        lambda: ["TensorrtExecutionProvider", "CUDAExecutionProvider",
                                 CPU_PROVIDER])
    assert ort_providers_for("gpu") == ["CUDAExecutionProvider", CPU_PROVIDER]

    monkeypatch.setattr(device_mod, "available_ort_providers", lambda: [CPU_PROVIDER])
    assert ort_providers_for("gpu") == [CPU_PROVIDER]
    with pytest.raises(RuntimeError):
        ort_providers_for("gpu", allow_fallback=False)


# ---------------------------------------------------------------- registry
def test_registry_seeds_and_selects(engine, settings):
    sel = tts_registry.selection(engine, settings)
    assert sel is not None
    assert sel.kind in {"kokoro", "supertonic3", "fake", "auto"}
    assert sel.device is None                 # inherit -> prefer GPU when usable

    with engine.connect() as conn:
        providers = db.list_tts_providers(conn)
    assert providers, "a local provider should have been seeded"


def test_registry_reads_admin_configuration(engine, settings):
    with engine.begin() as conn:
        pid = db.create_tts_provider(
            conn, name="super", kind="supertonic3", device="cpu",
            model_dir="/models/supertonic-3", total_steps=10)["id"]
        pid_fallback = db.create_tts_provider(conn, name="fallback", kind="kokoro")["id"]
        db.set_tts_route(conn, "render", provider_id=pid,
                         fallback_provider_id=pid_fallback)

    sel = tts_registry.selection(engine, settings)
    assert sel is not None
    assert sel.kind == "supertonic3"
    assert sel.fallback_kinds == ("kokoro",)
    assert sel.chain == ("supertonic3", "kokoro")
    assert sel.device == "cpu"
    assert sel.models_dir == "/models/supertonic-3"
    assert sel.total_steps == 10

    # changing configuration changes the stamp (so caches rebuild and audit can see it)
    with engine.begin() as conn:
        db.update_tts_provider(conn, pid, {"device": "gpu"})
    assert tts_registry.selection(engine, settings).device == "gpu"
    assert tts_registry.selection(engine, settings).stamp != sel.stamp


def test_env_steps_override_the_route(settings, monkeypatch):
    """AAB_TTS_STEPS wins over the steps stored on the admin TTS route."""
    import dataclasses

    import aab_providers.router as router_mod
    from aab_providers.router import TTSSelection, build_provider_chain

    seen: list[int] = []

    class Stub:
        id = "supertonic3"
        model_id = "stub"
        is_fake = False

        def __init__(self, _settings, *, device=None, model_dir=None, total_steps=8):
            seen.append(total_steps)

        def is_available(self):
            return True

    monkeypatch.setattr(router_mod, "Supertonic3Provider", Stub, raising=False)
    import aab_providers.supertonic3 as super_mod
    monkeypatch.setattr(super_mod, "Supertonic3Provider", Stub)

    selection = TTSSelection(kind="supertonic3", chain=("supertonic3",), total_steps=10)
    build_provider_chain(dataclasses.replace(settings, tts_steps=6), selection)
    assert seen[-1] == 6

    seen.clear()
    build_provider_chain(dataclasses.replace(settings, tts_steps=None), selection)
    assert seen[-1] == 10


def test_settings_read_tts_steps_from_env(monkeypatch):
    from aab_core import Settings

    monkeypatch.setenv("AAB_TTS_STEPS", "6")
    assert Settings.load().tts_steps == 6
    monkeypatch.setenv("AAB_TTS_STEPS", "not-a-number")
    assert Settings.load().tts_steps is None
    monkeypatch.delenv("AAB_TTS_STEPS")
    assert Settings.load().tts_steps is None


def test_registry_ignores_disabled_providers(engine, settings):
    tts_registry.load(engine, settings)   # seed first
    with engine.begin() as conn:
        for row in db.list_tts_providers(conn):
            db.update_tts_provider(conn, row["id"], {"enabled": False})
    assert tts_registry.selection(engine, settings) is None


def test_supertonic3_requires_the_package(settings, monkeypatch):
    monkeypatch.setenv("AAB_TTS_AUTO_INSTALL", "off")   # don't pip install in tests
    try:
        Supertonic3Provider(settings)
    except ProviderUnavailable as exc:
        assert "supertonic" in str(exc).lower()
    else:
        pytest.skip("supertonic package is installed")


def test_unknown_engine_is_rejected(settings):
    from aab_providers import ProviderError
    with pytest.raises(ProviderError, match="unknown provider id"):
        build_provider(settings, type("S", (), {"chain": ("not-an-engine",),
                                                "kind": "not-an-engine",
                                                "fallback_kinds": (), "device": None,
                                                "models_dir": None, "total_steps": 8,
                                                "stamp": ""})())


# ---------------------------------------------------------------- admin API
def test_admin_tts_endpoints(settings, engine):
    client = TestClient(create_app(settings))

    page = client.get("/api/v1/admin/tts/config")
    assert page.status_code == 200, page.text
    body = page.json()
    assert "render" in body["tasks"]
    assert {"kokoro", "supertonic3", "fake"}.issubset(set(body["kinds"]))
    assert body["devices"] == ["auto", "cpu", "gpu"]
    assert "gpu_available" in body and "gpu_hardware" in body

    created = client.post("/api/v1/admin/tts/providers", json={
        "name": "super", "kind": "supertonic3", "device": "cpu", "total_steps": 10})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert created.json()["kind"] == "supertonic3"
    assert created.json()["device"] == "cpu"

    patched = client.patch(f"/api/v1/admin/tts/providers/{pid}", json={"device": "gpu"})
    assert patched.json()["device"] == "gpu"
    # explicit null clears the override -> inherit / prefer GPU
    cleared = client.patch(f"/api/v1/admin/tts/providers/{pid}", json={"device": None})
    assert cleared.json()["device"] is None

    routed = client.put("/api/v1/admin/tts/routes/render", json={"provider_id": pid})
    assert routed.status_code == 200, routed.text
    assert routed.json()["provider_id"] == pid

    actions = [item["action"] for item in client.get("/api/v1/admin/audit").json()["items"]]
    assert "tts.provider.create" in actions and "tts.route.set" in actions


def test_supertonic_auto_install_verifies_importability(monkeypatch):
    import subprocess as sp
    import aab_providers.supertonic3 as st

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return sp.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(st.subprocess, "run", fake_run)
    monkeypatch.setattr(st.shutil, "which", lambda name: None)

    # returncode 0 but module not importable -> not success; tries next installer
    monkeypatch.setattr(st.importlib, "import_module",
                        lambda name: (_ for _ in ()).throw(ImportError("nope")))
    assert st._install_supertonic_package() is False
    assert len(calls) >= 1

    # returncode 0 AND importable in THIS interpreter -> success
    calls.clear()
    monkeypatch.setattr(st.importlib, "import_module", lambda name: object())
    assert st._install_supertonic_package() is True


def test_supertonic_auto_install_can_be_disabled(monkeypatch):
    import aab_providers.supertonic3 as st

    def boom(name):
        raise ImportError(name)

    monkeypatch.setattr(st.importlib, "import_module", boom)
    monkeypatch.setenv("AAB_TTS_AUTO_INSTALL", "off")
    monkeypatch.setattr(st, "_install_supertonic_package",
                        lambda: pytest.fail("must not install"))
    with pytest.raises(st.ProviderUnavailable):
        st._ensure_supertonic()


def test_supertonic_duration_extraction_is_numpy_safe():
    import numpy as np
    import aab_providers.supertonic3 as st

    # Supertonic returns duration as a numpy array, not a scalar (numpy 2 rejects float()).
    assert st._duration_ms(np.array([1.5], dtype=np.float32), 999) == 1500
    assert st._duration_ms(np.array([[1.0, 0.25]], dtype=np.float64), 999) == 1250
    assert st._duration_ms(2, 999) == 2000
    # Junk / empty / non-positive -> fall back to the real sample count.
    assert st._duration_ms(None, 321) == 321
    assert st._duration_ms(np.array([]), 321) == 321
    assert st._duration_ms(np.array([np.nan]), 321) == 321
    assert st._duration_ms(np.array([0.0]), 321) == 321
    assert st._duration_ms("nope", 321) == 321


def test_supertonic_trims_padded_silence():
    import numpy as np
    import aab_providers.supertonic3 as st

    sr = 44100
    speech = (np.sin(np.linspace(0, 2 * np.pi * 440, sr // 2)) * 0.2).astype(np.float32)
    padded = np.concatenate([
        np.zeros(sr // 2, dtype=np.float32),   # 500 ms lead
        speech,                                 # 500 ms of tone
        np.zeros(sr, dtype=np.float32),         # 1 s tail
    ])
    trimmed = st._trim_silence(padded, sr)
    assert trimmed.size < padded.size
    # Voice is kept (not clipped to nothing) and the long dead tail is gone.
    assert trimmed.size >= speech.size
    assert np.max(np.abs(trimmed)) > 0.1
    # All-silent input is returned unchanged rather than collapsed to zero length.
    silent = np.zeros(sr, dtype=np.float32)
    assert st._trim_silence(silent, sr).size == silent.size


def test_supertonic_synthesize_accepts_numpy_array_duration():
    import threading
    import numpy as np
    import aab_providers.supertonic3 as st
    from aab_providers import TTSLine, Voice

    provider = st.Supertonic3Provider.__new__(st.Supertonic3Provider)
    provider.total_steps = 8
    provider.speed = 1.0
    provider.sample_rate = 44100
    provider.max_chars_per_line = 400
    provider._lock = threading.Lock()
    provider._styles = {}

    class _FakeTTS:
        def get_voice_style(self, voice_name):
            return object()

        def synthesize(self, text, **kwargs):
            # Current SDK: waveform (1, N) + duration as a numpy array, not a scalar.
            return np.zeros((1, 4410), dtype=np.float32), np.array([0.1], dtype=np.float32)

    provider._tts = _FakeTTS()
    parts = provider.synthesize([TTSLine(line_id="l1", text="hi", lang="en")],
                                Voice(preset_id="M1", speed=1.0))
    assert len(parts) == 1
    assert parts[0].sample_rate == 44100
    assert parts[0].duration_ms == 100  # reported duration, not float(array) crash


# ---------------------------------------------------------------- language coverage


def test_kokoro_picks_a_voice_that_speaks_the_line_language():
    bank = ["af_heart", "ef_dora", "hf_alpha"]
    assert _voice_for_language("af_heart", "en", bank) == "af_heart"
    assert _voice_for_language("af_heart", "es", bank) == "ef_dora"
    assert _voice_for_language("af_heart", "hi", bank) == "hf_alpha"
    # Unknown metadata (custom voice) is kept rather than swapped.
    assert _voice_for_language("custom", "es", ["custom"]) == "custom"


def test_kokoro_refuses_unsupported_languages_instead_of_speaking_them_in_english():
    provider = object.__new__(KokoroProvider)  # skip model loading for this check
    with pytest.raises(ProviderUnavailable, match="kokoro cannot narrate ru"):
        provider.synthesize(
            [TTSLine(line_id="l1", text="Это русский текст.", lang="ru")],
            Voice(preset_id="af_heart"),
        )
