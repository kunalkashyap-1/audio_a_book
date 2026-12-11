"""Supertonic 3 (Supertone, 99M ONNX, 44.1 kHz, 31 languages + ``na``) provider.

Local speech with no GPU requirement; uses ONNX Runtime via the ``supertonic`` package
(``pip install supertonic``). Model assets are ~400 MB; the SDK downloads them once into
``~/.cache/supertonic3`` unless ``model_dir`` points at an already-downloaded copy. Ten
built-in voice styles (M1-M5, F1-F5) plus custom Voice Builder JSON styles.

Device: ``auto`` prefers a GPU execution provider when onnxruntime has one and falls
back to CPU; ``cpu`` forces CPU; ``gpu`` requests a GPU execution provider. The SDK
serves CPU-only installs gracefully. Model identity is in the render key, so switching
engines or devices produces a new generation rather than reusing stale audio.
"""

from __future__ import annotations

import importlib
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from aab_core import Settings

from . import AudioPart, ProviderError, ProviderUnavailable, TTSLine, TTSProvider, Voice
from .device import AUTO, CPU, GPU, ort_providers_for, resolve_device

log = logging.getLogger("aab.tts")

MODEL_ID = "supertonic-3"
# 3.1 adds trailing/leading silence trimming, so cached 3.0 renders must re-key.
MODEL_VERSION = "3.1"
VOICE_BANK = ["M1", "M2", "M3", "M4", "M5", "F1", "F2", "F3", "F4", "F5"]
VOICE_TRAITS: dict[str, dict] = {
    "M1": {"gender": "m", "accent": "na", "age": "adult"},
    "M2": {"gender": "m", "accent": "na", "age": "adult"},
    "M3": {"gender": "m", "accent": "na", "age": "adult"},
    "M4": {"gender": "m", "accent": "na", "age": "adult"},
    "M5": {"gender": "m", "accent": "na", "age": "adult"},
    "F1": {"gender": "f", "accent": "na", "age": "adult"},
    "F2": {"gender": "f", "accent": "na", "age": "adult"},
    "F3": {"gender": "f", "accent": "na", "age": "adult"},
    "F4": {"gender": "f", "accent": "na", "age": "adult"},
    "F5": {"gender": "f", "accent": "na", "age": "adult"},
}
SUPPORTED_LANGS = {
    "ar", "bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr", "hi", "hr", "hu",
    "id", "it", "ko", "lt", "lv", "nl", "pl", "pt", "ro", "ru", "sk", "sl", "sv", "tr",
    "uk", "vi", "ja", "na",
}
_LANG_ALIASES = {"en-us": "en", "en-gb": "en", "pt-br": "pt",
                 "fr-fr": "fr", "es-es": "es"}


def _ensure_supertonic():
    """Return the ``supertonic`` module, installing the package if it is missing.

    Supertonic 3 should be ready to use: a missing package is installed automatically
    (``uv pip install supertonic`` / ``pip install supertonic``) with a log line, then
    model assets (~400 MB) are fetched once by the SDK (``auto_download``) into
    ``~/.cache/supertonic3``. Every step is best-effort; failure raises
    :class:`ProviderUnavailable` so the provider chain can degrade.
    """
    try:
        return importlib.import_module("supertonic")
    except Exception:
        pass

    if _auto_install_enabled() and _install_supertonic_package():
        try:
            return importlib.import_module("supertonic")
        except Exception as exc:
            raise ProviderUnavailable(
                f"supertonic package installed but not importable: {exc}") from exc
    raise ProviderUnavailable(
        "supertonic not installed and automatic installation failed; "
        "install it manually: uv pip install supertonic")


def _auto_install_enabled() -> bool:
    return os.environ.get("AAB_TTS_AUTO_INSTALL", "1").strip().lower() not in {
        "0", "off", "false", "no"}


def _install_supertonic_package() -> bool:
    log.warning("supertonic not installed; attempting automatic installation "
                "(uv pip install supertonic / pip install supertonic)...")
    exe = sys.executable or "python3"
    # Dedicated target guarantees a writable, importable location regardless of the
    # interpreter's site-packages permissions or user-site configuration.
    target = Path(os.environ.get("AAB_TTS_SUPERTONIC_TARGET")
                  or (Path.home() / ".cache" / "aab-supertonic-pkgs"))
    try:
        target.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    uv = shutil.which("uv")
    pip = shutil.which("pip") or "pip"
    attempts: list[list[str]] = []
    if uv:
        attempts.append([uv, "pip", "install", "--python", exe, "supertonic"])
    attempts.append([exe, "-m", "pip", "install", "supertonic"])
    attempts.append([exe, "-m", "ensurepip"])  # bootstrap pip; verified below
    attempts.append([exe, "-m", "pip", "install", "supertonic"])
    attempts.append([pip, "install", "supertonic"])
    # Fall back to an isolated directory and put it on sys.path ourselves.
    if uv:
        attempts.append([uv, "pip", "install", "--target", str(target), "supertonic"])
    attempts.append([exe, "-m", "pip", "install", "--target", str(target), "supertonic"])
    attempts.append([pip, "install", "--target", str(target), "supertonic"])

    for command in attempts:
        try:
            log.warning("supertonic: running %s", " ".join(command))
            result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        except Exception as exc:
            log.warning("supertonic install attempt failed: %s", exc)
            continue
        output = (result.stderr or result.stdout or "").strip()
        if result.returncode != 0:
            log.warning("supertonic install attempt returned %d: %s",
                        result.returncode, output[:400])
            continue
        if output:
            log.warning("supertonic installer output: %s", output[:300])
        importlib.invalidate_caches()
        # Always expose the isolated target too.
        _add_to_sys_path(str(target))
        # A zero exit is not enough: verify THIS interpreter can import it now.
        try:
            importlib.import_module("supertonic")
        except Exception as exc:
            log.warning("supertonic install ran but module still not importable in %s: %s; "
                        "sys.path has %d entries; trying next installer",
                        exe, exc, len(sys.path))
            continue
        log.warning("supertonic package installed automatically; "
                    "model assets will download once (~400 MB) if not already present")
        return True
    return False


def _add_to_sys_path(directory: str) -> None:
    import site
    if not directory:
        return
    try:
        site.addsitedir(directory)
    except Exception:
        pass
    if directory not in sys.path:
        sys.path.insert(0, directory)


def _language(code: str) -> str:
    """Base language requested by a line; unsupported codes are not rewritten."""
    key = (code or "").strip().lower().replace("_", "-")
    return _LANG_ALIASES.get(key, key.split("-")[0] if key else "")


def _lang(code: str) -> str:
    key = _language(code)
    return key if key in SUPPORTED_LANGS else "na"


class Supertonic3Provider(TTSProvider):
    id = "supertonic3"
    model_id = MODEL_ID
    model_version = MODEL_VERSION
    sample_rate = 44100
    max_chars_per_line = 400
    presets = list(VOICE_BANK)

    def __init__(self, settings: Settings, *, device: str | None = None,
                 model_dir: str | Path | None = None, total_steps: int = 8,
                 speed: float = 1.0) -> None:
        supertonic = _ensure_supertonic()

        self.total_steps = max(2, min(12, int(total_steps)))
        self.speed = speed
        self.requested_device = (device or getattr(settings, "tts_device", None) or AUTO)
        self.device = resolve_device(self.requested_device)
        self.effective_providers: list[str] = []
        self.weights_sha256 = "supertonic-3-openrail-99m"
        self.model_dir = str(model_dir) if model_dir else None
        self._lock = threading.Lock()
        self._styles: dict[str, object] = {}

        # Model installation is automatic: fetch ~400 MB once, unless assets already
        # exist at model_dir. Failures surface as ProviderUnavailable for chain fallback.
        kwargs: dict = {"auto_download": True}
        if model_dir:
            kwargs["model_dir"] = str(model_dir)
        try:
            self._tts = supertonic.TTS(**kwargs)
        except TypeError:
            # Older SDK signature; positional-only fallback.
            self._tts = supertonic.TTS(str(model_dir) if model_dir else None)
        except Exception as exc:
            raise ProviderUnavailable(f"Supertonic 3 failed to load: {exc}") from exc

        self._apply_device_providers()
        log.info("supertonic3 device=%s requested=%s steps=%d providers=%s",
                 self.device, self.requested_device, self.total_steps,
                 self.effective_providers or ["CPUExecutionProvider"])

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        """Drop the engine and cached voice styles so the caller can reclaim memory."""
        self._styles.clear()
        self._tts = None

    # ------------------------------------------------------------------ device
    def _apply_device_providers(self) -> None:
        """Best-effort re-selection of ONNX Runtime execution providers for inner sessions."""
        self.effective_providers: list[str] = []
        try:
            import onnxruntime as rt
            session_type = rt.InferenceSession
        except Exception:  # pragma: no cover - supertonic would have failed already
            return
        sessions = list(_walk_sessions(self._tts, session_type))
        if self.device == GPU:
            try:
                ordered = ort_providers_for(GPU)
            except Exception:
                ordered = []
            for obj in sessions:
                try:
                    obj.set_providers(ordered)
                except Exception as exc:  # pragma: no cover - version differences
                    log.warning("supertonic3: could not select GPU provider (%s)", exc)
        # Report what ONNX Runtime will actually run on, not just what was requested.
        for obj in sessions:
            try:
                providers = list(obj.get_providers())
            except Exception:  # pragma: no cover - version differences
                continue
            for provider in providers:
                if provider not in self.effective_providers:
                    self.effective_providers.append(provider)

    # ------------------------------------------------------------------ synthesis
    def _style(self, voice: Voice):
        preset = (voice.preset_id or VOICE_BANK[0]).strip() or VOICE_BANK[0]
        if preset in self._styles:
            return self._styles[preset]
        json_path = Path(preset)
        try:
            if json_path.suffix == ".json" and json_path.exists():
                style = self._tts.get_voice_style_from_path(str(json_path))
            else:
                name = preset if preset in VOICE_BANK else VOICE_BANK[0]
                try:
                    style = self._tts.get_voice_style(voice_name=name)
                except Exception:
                    if name != VOICE_BANK[0]:
                        name = VOICE_BANK[0]
                        style = self._tts.get_voice_style(voice_name=name)
                    else:
                        raise
            key = preset if json_path.suffix == ".json" else name
        except Exception as exc:
            raise ProviderError(f"Supertonic 3 voice {preset!r} failed: {exc}") from exc
        self._styles[key] = style
        return style

    def validate_text(self, text: str) -> list[str]:
        """Characters the SDK's text index cannot read. Empty means valid.

        The SDK checks the whole line before synthesis; using the same index here lets
        the worker fail one job with the offending segment instead of letting an
        unreadable line poison a sixteen-line batch.
        """
        try:
            ok, unsupported = self._tts.model.text_processor.validate_text(text)
        except Exception:
            return []
        if ok:
            return []
        return [str(item) for item in (unsupported or ["invalid"])]

    def synthesize(self, lines: list[TTSLine], voice: Voice) -> list[AudioPart]:
        import numpy as np

        unsupported = sorted({_language(line.lang) for line in lines}
                             - (SUPPORTED_LANGS - {"na"}))
        if unsupported:
            # ``_lang`` would map these to the SDK's ``na`` fallback, which reads the
            # text with the wrong phonemizer. Fail so the chain/preflight can stop
            # instead of publishing audio in the wrong language.
            raise ProviderUnavailable(
                "supertonic3 cannot narrate " + ", ".join(unsupported)
                + "; no phonemizer is available for that language")

        speed = max(0.7, min(2.0, voice.speed * self.speed))
        parts: list[AudioPart] = []
        with self._lock:
            style = self._style(voice)
            for line in lines:
                pace = {"slow": 0.9, "fast": 1.1}.get(line.pace, 1.0)
                try:
                    samples, _ = self._tts.synthesize(
                        line.text, voice_style=style, total_steps=self.total_steps,
                        speed=max(0.7, min(2.0, speed * pace)),
                        max_chunk_length=max(80, self.max_chars_per_line),
                        lang=_lang(line.lang), verbose=False)
                except Exception as exc:
                    raise ProviderError(f"Supertonic 3 synthesis failed: {exc}") from exc
                array = np.asarray(samples, dtype=np.float32).reshape(-1)
                # The SDK pads short utterances with ~1 s of silence. Trim it so short
                # dialogue does not leave dead air (or trip the QC silence check); the
                # trimmed sample count is the real duration.
                array = _trim_silence(array, self.sample_rate)
                pcm = (np.clip(array, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                duration_ms = int(round(len(array) / self.sample_rate * 1000))
                parts.append(AudioPart(line_id=line.line_id, pcm=pcm,
                                       sample_rate=self.sample_rate,
                                       duration_ms=duration_ms))
        return parts

    def voice_traits(self) -> dict[str, dict]:
        # All ten built-in voices synthesise every supported language.
        languages = sorted(SUPPORTED_LANGS - {"na"})
        return {key: {**value, "languages": languages}
                for key, value in VOICE_TRAITS.items()}

    def capabilities(self) -> dict:
        caps = super().capabilities()
        caps.update({
            "languages": sorted(SUPPORTED_LANGS - {"na"}),
            "device": self.device,
            "requested_device": self.requested_device,
            "sample_rates": [self.sample_rate],
            "note": "44.1 kHz; 31 languages + na fallback; no GPU required",
        })
        return caps


def _duration_ms(value, fallback_ms: int) -> int:
    """Best-effort duration (ms) from any scalar/array; ``fallback_ms`` on junk."""
    try:
        import numpy as np
        arr = np.asarray(value, dtype=np.float64).reshape(-1)
        if arr.size and np.isfinite(arr).all():
            total_seconds = float(arr.sum())
            if total_seconds > 0:
                return int(round(total_seconds * 1000))
    except Exception:
        pass
    return int(fallback_ms)


SILENCE_FRAME_MS = 20
# ~-50 dBFS: below this a 20 ms frame carries no useful speech.
SILENCE_RMS = 3e-3
TRIM_LEAD_MS = 60
TRIM_TAIL_MS = 100


def _trim_silence(samples, sample_rate: int):
    """Trim leading/trailing near-silence while keeping a short natural margin.

    The SDK pads short lines with roughly a second of silence; without trimming that
    becomes audible dead air between lines and makes one-word dialogue fail the QC
    silence check. All-silent output is returned unchanged so the caller still records
    (and QC flags) it rather than emitting a zero-length part.
    """
    import numpy as np

    if samples.size == 0:
        return samples
    frame = max(1, int(sample_rate * SILENCE_FRAME_MS / 1000))
    frames = samples.size // frame
    if frames < 2:
        return samples
    chunk = samples[:frames * frame].reshape(frames, frame)
    rms = np.sqrt(np.mean(chunk * chunk, axis=1))
    voiced = np.flatnonzero(rms >= SILENCE_RMS)
    if voiced.size == 0:
        return samples
    lead = int(sample_rate * TRIM_LEAD_MS / 1000)
    tail = int(sample_rate * TRIM_TAIL_MS / 1000)
    start = max(0, int(voiced[0]) * frame - lead)
    end = min(samples.size, (int(voiced[-1]) + 1) * frame + tail)
    return samples[start:end]


def _walk_sessions(obj, session_type, *, depth: int = 0, seen=None):
    """Yield onnxruntime InferenceSession instances hiding inside a provider object."""
    if session_type is None or depth > 3:
        return
    seen = seen if seen is not None else set()
    if id(obj) in seen:
        return
    seen.add(id(obj))
    if isinstance(obj, session_type):
        yield obj
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            yield from _walk_sessions(item, session_type, depth=depth + 1, seen=seen)
    elif isinstance(obj, dict):
        for item in obj.values():
            yield from _walk_sessions(item, session_type, depth=depth + 1, seen=seen)
    else:
        for name in getattr(obj, "__dict__", {}):
            try:
                value = getattr(obj, name)
            except Exception:
                continue
            yield from _walk_sessions(value, session_type, depth=depth + 1, seen=seen)


__all__ = ["Supertonic3Provider", "MODEL_ID", "MODEL_VERSION", "VOICE_BANK", "CPU", "GPU"]
