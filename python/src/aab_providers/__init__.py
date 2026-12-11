"""Provider boundary. The only package allowed to know a vendor exists.

At zero-cost launch the "vendor" is a local ONNX model or a deterministic fake. Adding a
paid provider is one module plus one registry entry; no call site changes (ADR-0005).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from aab_core import Settings


class ProviderError(Exception):
    code = "unknown"
    retryable = False

    def __init__(self, message: str = "", *, detail: dict | None = None) -> None:
        super().__init__(message)
        # Durable, redacted context for the job timeline (never raw source text).
        self.detail = detail


class ProviderUnavailable(ProviderError):
    code = "unavailable"
    retryable = True


class UnsupportedLanguage(ProviderError):
    """No configured engine has a phonemizer/voice for the requested language."""

    code = "unsupported_language"
    retryable = False


class InvalidText(ProviderError):
    """The provider's text index cannot read a line; retrying the same text is futile."""

    code = "invalid_text"
    retryable = False


@dataclass(frozen=True)
class TTSLine:
    line_id: str
    text: str
    lang: str = "en"
    emotion: str = "neutral"
    intensity: int = 1
    pace: str = "normal"
    style: str = "plain"
    seed: int = 0


@dataclass(frozen=True)
class AudioPart:
    line_id: str
    pcm: bytes          # signed 16-bit little-endian, mono
    sample_rate: int
    duration_ms: int


@dataclass(frozen=True)
class Voice:
    preset_id: str | None = None
    reference_path: str | None = None
    revision: int = 1
    speed: float = 1.0


class TTSProvider(ABC):
    id: str
    model_id: str
    model_version: str
    weights_sha256: str
    sample_rate: int = 24000
    max_chars_per_line: int = 320
    presets: list[str]
    # The deterministic development voice is not a language engine: a chain that only
    # contains it must not block offline/test renders, but it never counts as support.
    is_fake = False

    @abstractmethod
    def synthesize(self, lines: list[TTSLine], voice: Voice) -> list[AudioPart]:
        """One call, many lines. Batching is part of the contract, not an optimisation."""

    def close(self) -> None:
        """Release heavyweight runtime state (ONNX sessions) held by this provider.

        The worker calls this when a low-memory host rolls the TTS engine down after
        an idle period. Safe to call twice; a closed provider must not be used again.
        """

    def voice_traits(self) -> dict[str, dict]:
        """Optional preset metadata for persona-based voice casting.

        Keys are preset ids; values may contain ``gender`` (f/m), ``accent`` (us/gb),
        ``age`` and ``tags``. Providers without metadata get the deterministic rotation.
        """
        return {}

    def capabilities(self) -> dict:
        return {
            "kind": "tts",
            "languages": ["en"],
            "voice_sources": ["preset"],
            "emotion_control": "none",
            "max_chars_per_line": self.max_chars_per_line,
            "max_batch_lines": 32,
            "deterministic_seed": True,
            "sample_rates": [self.sample_rate],
            "weights_sha256": self.weights_sha256,
        }


def build_provider(settings: Settings, selection=None) -> TTSProvider:
    """Resolve the provider from configuration, degrading rather than failing.

    ``auto`` prefers real speech, then the deterministic fake. The pipeline must always
    run, even on a machine with no models downloaded. ``selection`` carries a
    runtime-resolved (admin-managed) choice; when given it overrides the environment.
    """
    from .router import ProviderRouter, build_provider_chain
    chain = build_provider_chain(settings, selection)
    if not chain:
        raise ProviderError("no usable TTS provider")
    if len(chain) == 1:
        return chain[0]
    return ProviderRouter(chain, allow_fake_fallback=settings.allow_fake_fallback)


def language_key(value: str | None) -> str:
    """Base language code used by voice banks: ``en-US`` → ``en``, ``zh_Hans`` → ``zh``."""
    return (value or "").strip().lower().replace("_", "-").split("-")[0]


def engine_chain(provider: TTSProvider) -> list[TTSProvider]:
    """The ordered engines behind a router/guard, or the provider itself."""
    chain = getattr(provider, "chain", None)
    return list(chain) if chain else [provider]


def supported_languages(provider: TTSProvider) -> set[str] | None:
    """Languages the configured *real* engines can narrate.

    ``None`` means the chain contains only the deterministic fake voice, which is used
    by tests/offline installs and must not block a render. A fake fallback appended to a
    real chain never contributes support, so an unsupported language is reported instead
    of silently rendering beeps.
    """
    real = [item for item in engine_chain(provider)
            if not getattr(item, "is_fake", False)]
    if not real:
        return None
    languages: set[str] = set()
    for item in real:
        try:
            capabilities = item.capabilities()
        except Exception:  # a broken capability probe must not claim support
            continue
        for code in capabilities.get("languages") or []:
            key = language_key(code)
            if key and key != "na":
                languages.add(key)
    return languages


def unsupported_languages(provider: TTSProvider, languages) -> list[str]:
    """Base codes in ``languages`` that no real configured engine can narrate."""
    supported = supported_languages(provider)
    if supported is None:
        return []
    requested = {language_key(code) for code in languages}
    return sorted(code for code in requested if code and code not in supported)


def require_supported_languages(provider: TTSProvider, languages) -> None:
    """Fail before synthesis when the active chain has no voice for a language."""
    missing = unsupported_languages(provider, languages)
    if not missing:
        return
    supported = sorted(supported_languages(provider) or ())
    detail = (f" Configured engines support: {', '.join(supported)}."
              if supported else "")
    raise UnsupportedLanguage(
        "No configured speech engine can narrate "
        + ", ".join(repr(code) for code in missing)
        + "."
        + detail
        + " Choose an engine that supports it in Admin → Speech synthesis,"
        + " or import a book in a supported language."
    )
