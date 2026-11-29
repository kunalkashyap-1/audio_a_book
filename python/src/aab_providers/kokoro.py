"""Kokoro-82M on ONNX Runtime (CPU or CUDA), with real speech at zero cost.

Apache-2.0 weights, ~90 MB int8. The execution device is selected with
``AAB_KOKORO_DEVICE=auto|gpu|cpu``; ``auto`` prefers CUDA when it is actually usable
and falls back to CPU. This is the launch provider; a hosted TTS upgrade is a different
render set because the model identity is in the key.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path

from aab_core import Settings

from . import AudioPart, ProviderError, ProviderUnavailable, TTSLine, TTSProvider, Voice

log = logging.getLogger("aab.tts")

VOICE_BANK = [
    "af_heart", "am_michael", "bf_emma", "bm_george", "af_bella",
    "am_adam", "bf_isabella", "bm_lewis", "af_nicole", "am_onyx",
]
_LANGS = {"en": "en-us", "en-us": "en-us", "en-gb": "en-gb", "es": "es",
          "fr": "fr-fr", "it": "it", "pt": "pt-br", "hi": "hi", "ja": "ja", "zh": "cmn"}
# Explicit casting metadata. The prefixes are conventional (af/am = US, bf/bm = UK), but
# keeping the map here means the rest of the app never has to parse vendor voice names.
VOICE_TRAITS: dict[str, dict] = {
    "af_heart": {"gender": "f", "accent": "us", "age": "adult", "tags": ["warm", "calm"]},
    "af_bella": {"gender": "f", "accent": "us", "age": "adult", "tags": ["bright", "expressive"]},
    "af_nicole": {"gender": "f", "accent": "us", "age": "adult", "tags": ["clear", "neutral"]},
    "bf_emma": {"gender": "f", "accent": "gb", "age": "adult", "tags": ["warm", "calm"]},
    "bf_isabella": {"gender": "f", "accent": "gb", "age": "adult", "tags": ["expressive"]},
    "am_michael": {"gender": "m", "accent": "us", "age": "adult", "tags": ["warm", "deep"]},
    "am_adam": {"gender": "m", "accent": "us", "age": "adult", "tags": ["neutral"]},
    "am_onyx": {"gender": "m", "accent": "us", "age": "adult", "tags": ["deep", "steady"]},
    "bm_george": {"gender": "m", "accent": "gb", "age": "adult", "tags": ["warm"]},
    "bm_lewis": {"gender": "m", "accent": "gb", "age": "adult", "tags": ["deep", "steady"]},
}
_CUDA = "CUDAExecutionProvider"
_CPU = "CPUExecutionProvider"


class KokoroProvider(TTSProvider):
    id = "local"
    model_id = "kokoro-82m"
    model_version = "1.0-int8"
    sample_rate = 24000
    max_chars_per_line = 400
    presets = VOICE_BANK

    def __init__(self, settings: Settings, *, device: str | None = None,
                 models_dir=None) -> None:
        try:
            import numpy  # noqa: F401
            import onnxruntime as rt
            from kokoro_onnx import Kokoro
        except Exception as exc:  # pragma: no cover - optional dependency
            raise ProviderUnavailable(
                "kokoro-onnx not installed. Run: uv pip install -e '.[kokoro]'") from exc

        directory = models_dir or settings.models_dir
        model = self._find(directory, ["kokoro-v1.0.int8.onnx", "kokoro-v1.0.onnx"])
        voices = self._find(directory, ["voices-v1.0.bin", "voices.bin"])
        if not model or not voices:
            raise ProviderUnavailable(
                f"Kokoro model files not found in {directory}. Run scripts/setup_tts.sh")

        # espeak's word-count check fires for ordinary English (contractions, numbers,
        # punctuation: one input word -> several phoneme words). Kokoro filters phonemes
        # to its own vocabulary anyway, so these warnings are pure log noise. phonemizer
        # documents this exact logger as the supported way to quiet them; ERROR still
        # lets genuine failures through.
        logging.getLogger("phonemizer").setLevel(logging.ERROR)

        self.weights_sha256 = self._file_hash(model)
        # Admin/dynamic selection wins; then AAB_TTS_DEVICE; then AAB_KOKORO_DEVICE.
        chosen = (device or getattr(settings, "tts_device", None)
                  or getattr(settings, "kokoro_device", None) or "auto")
        chosen = chosen.strip().lower() if isinstance(chosen, str) else "auto"
        session, self.device = self._session(rt, model, chosen)
        # kokoro_onnx.from_session reads this attribute, which its own create_session()
        # sets. We build the session ourselves to pin the execution provider.
        session._model_path = str(model)
        self._kokoro = Kokoro.from_session(session, str(voices))
        self._lock = threading.Lock()
        self._available: list[str] | None = None
        available = set(self._voices())
        missing = [preset for preset in VOICE_BANK if preset not in available]
        if missing:
            log.warning("kokoro: voice bank entries unavailable in model: %s",
                        ", ".join(missing))
        # Keep the casting bank in sync with what the model can actually synthesise, so a
        # persona pick never silently degrades to available[0] at render time.
        self.presets = [preset for preset in VOICE_BANK if preset in available]
        if not self.presets:
            self.presets = list(available) or list(VOICE_BANK)
        log.info("kokoro device=%s provider=%s model=%s voices=%d",
                 device, self.device, model.name, len(self.presets))

    @staticmethod
    def _session(rt, model: Path, device: str):
        """Return an ONNX session on the requested device, or a clear error."""
        if device not in {"auto", "gpu", "cpu"}:
            raise ProviderError(
                f"invalid AAB_KOKORO_DEVICE={device!r}; use auto, gpu or cpu")

        available = set(rt.get_available_providers())
        if device == "cpu":
            candidates = [_CPU]
        elif device == "gpu":
            if _CUDA not in available:
                raise ProviderUnavailable(
                    "Kokoro GPU requested but CUDAExecutionProvider is unavailable; "
                    "install the GPU extra (AAB_PY_EXTRAS=dev,kokoro-gpu) and an "
                    "NVIDIA runtime, or use AAB_KOKORO_DEVICE=auto|cpu")
            candidates = [_CUDA]
        else:
            candidates = ([_CUDA] if _CUDA in available else []) + [_CPU]

        for index, provider in enumerate(candidates):
            try:
                return rt.InferenceSession(str(model), providers=[provider]), provider
            except Exception as exc:
                # CUDA can be registered in the build but fail at runtime (driver,
                # container toolkit, out of VRAM). `auto` degrades to CPU; explicit
                # `gpu` must say so instead of silently rendering on CPU.
                if device == "gpu" or index == len(candidates) - 1:
                    raise ProviderUnavailable(
                        f"Kokoro {provider} session failed: {exc}") from exc
                log.warning("kokoro: %s unavailable (%s); falling back to CPU", provider, exc)

        raise ProviderUnavailable("Kokoro: no usable ONNX execution provider")  # pragma: no cover

    @staticmethod
    def _find(directory: Path, names: list[str]) -> Path | None:
        for name in names:
            candidate = directory / name
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _file_hash(path: Path) -> str:
        sidecar = path.with_suffix(path.suffix + ".sha256")
        if sidecar.exists():
            return sidecar.read_text().strip()
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        value = digest.hexdigest()
        try:
            sidecar.write_text(value)
        except OSError:
            pass
        return value

    def _voices(self) -> list[str]:
        if self._available is None:
            try:
                self._available = list(self._kokoro.get_voices())
            except Exception:
                self._available = list(VOICE_BANK)
        return self._available

    def synthesize(self, lines: list[TTSLine], voice: Voice) -> list[AudioPart]:
        import numpy as np

        requested = voice.preset_id or self.presets[0]
        available = self._voices()
        if requested not in available:
            requested = available[0]

        parts: list[AudioPart] = []
        with self._lock:
            for line in lines:
                speed = voice.speed * {"slow": 0.9, "fast": 1.1}.get(line.pace, 1.0)
                speed = max(0.6, min(1.6, speed))
                lang = _LANGS.get(line.lang.lower(), "en-us")
                samples, sr = self._kokoro.create(
                    line.text, voice=requested, speed=speed, lang=lang)
                pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                duration_ms = int(len(samples) / sr * 1000)
                parts.append(AudioPart(line_id=line.line_id, pcm=pcm,
                                       sample_rate=sr, duration_ms=duration_ms))
        return parts

    def voice_traits(self) -> dict[str, dict]:
        return {key: dict(value) for key, value in VOICE_TRAITS.items()}

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps.update({
            "languages": ["en", "es", "fr", "it", "pt", "hi", "ja", "zh"],
            "max_batch_lines": 32,
            "device": self.device,
            "note": "emotion is expressed only through pace at this model; "
                    "the directive still enters the render key",
        })
        return caps
