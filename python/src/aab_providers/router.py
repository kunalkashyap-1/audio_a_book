"""Provider router (spec roadmap Phase 4, A-2): a configured chain of providers
with fallback.

Chain source (re-read on every call):

- ``AAB_PROVIDER_CHAIN`` — comma-separated ids, e.g. ``kokoro,fake``.
- Default — ``AAB_TTS_PROVIDER``: ``auto`` → [kokoro, fake]; ``kokoro`` → [kokoro];
  ``fake`` → [fake].

``build_provider`` returns the first usable provider of the chain; ``ProviderRouter``
wraps the chain and falls back per ``synthesize`` call when the active provider raises.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("aab.tts")

from aab_core import AabError, Settings

from . import (AudioPart, ProviderError, ProviderUnavailable, TTSProvider,
               UnsupportedLanguage, unsupported_languages)


@dataclass(frozen=True)
class ProviderAttempt:
    """One failed engine in a fallback walk. ``message`` is redacted for job events."""

    provider_id: str
    model_id: str
    fake: bool
    error_code: str
    message: str


@dataclass(frozen=True)
class SynthesisOutcome:
    """What the chain actually produced, including provenance for durable logging."""

    parts: list[AudioPart]
    provider_id: str
    model_id: str
    model_version: str
    attempts: tuple[ProviderAttempt, ...] = ()
    fallback_used: bool = False
    fake: bool = False


class FakeFallbackBlocked(ProviderUnavailable):
    """A real engine failed and the only remaining engine is the deterministic fake."""

    code = "fake_fallback_blocked"
    retryable = False


# Never put a provider exception's raw text (which can quote the offending character)
# into a job event. System logs keep the full exception for diagnosis.
_SAFE_MESSAGES = {
    "invalid_text": "provider rejected the text as unreadable",
    "unavailable": "provider unavailable",
    "unsupported_language": "provider does not support the line language",
    "fake_fallback_blocked": "fake fallback blocked",
    "unknown": "provider failed",
}


def _safe_message(code: str) -> str:
    return _SAFE_MESSAGES.get(code, "provider failed")


@dataclass(frozen=True)
class TTSSelection:
    """Runtime-resolved TTS choice; overrides the environment for this job."""

    kind: str | None = None                    # kokoro | supertonic3 | fake | auto
    fallback_kinds: tuple[str, ...] = ()
    device: str | None = None                  # auto | cpu | gpu
    models_dir: str | None = None
    total_steps: int = 8
    stamp: str = ""
    chain: tuple[str, ...] = field(default_factory=tuple)   # explicit ordered ids


def build_provider_chain(settings: Settings, selection: TTSSelection | None = None,
                         ) -> list[TTSProvider]:
    """Build the ordered provider chain.

    An explicit ``selection`` (admin-managed, read from the database per job) wins; then
    ``AAB_PROVIDER_CHAIN``; then ``AAB_TTS_PROVIDER``. ``auto`` tries the local engines
    and keeps the deterministic fake as a last resort.
    """
    from .fake import FakeProvider
    from .kokoro import KokoroProvider
    from .supertonic3 import Supertonic3Provider

    engines = {"kokoro": KokoroProvider, "supertonic3": Supertonic3Provider,
               "supertone": Supertonic3Provider}

    device = selection.device if selection and selection.device else None
    models_dir = selection.models_dir if selection and selection.models_dir else None
    total_steps = selection.total_steps if selection else 8
    # AAB_TTS_STEPS is the operator's explicit knob (e.g. 6 on a slow CPU box) and
    # overrides the steps stored on the admin TTS route; the provider clamps 2-12.
    if settings.tts_steps is not None:
        total_steps = settings.tts_steps

    if selection and selection.chain:
        ids = list(selection.chain)
    elif selection and selection.kind:
        ids = [selection.kind, *selection.fallback_kinds]
    else:
        env_chain = os.environ.get("AAB_PROVIDER_CHAIN", "").strip()
        ids = ([c.strip() for c in env_chain.split(",") if c.strip()] if env_chain
               else [settings.tts_provider or "auto"])

    def instantiate(kind: str) -> TTSProvider | None:
        cls = engines.get(kind)
        if cls is KokoroProvider:
            return _instantiate(lambda s: cls(s, device=device, models_dir=models_dir),
                                settings, label=kind)
        if cls is Supertonic3Provider:
            return _instantiate(
                lambda s: cls(s, device=device, model_dir=models_dir,
                              total_steps=total_steps), settings, label=kind)
        if kind == "fake":
            return FakeProvider(settings)
        return None

    providers: list[TTSProvider] = []
    for id_ in ids:
        if id_ == "auto":
            # First working engine wins; `fake` is appended below, quietly, as a last resort.
            for candidate in ("supertonic3", "kokoro", "fake"):
                provider = instantiate(candidate)
                if provider is not None:
                    providers.append(provider)
                    break
        elif id_ == "kokoro":
            provider = _instantiate(
                lambda s: KokoroProvider(s, device=device, models_dir=models_dir),
                settings, label=id_)
            if provider is not None:
                providers.append(provider)
        elif id_ in {"supertonic3", "supertone"}:
            provider = _instantiate(
                lambda s: Supertonic3Provider(s, device=device, model_dir=models_dir,
                                              total_steps=total_steps), settings, label=id_)
            if provider is not None:
                providers.append(provider)
        elif id_ == "fake":
            providers.append(FakeProvider(settings))
        else:
            raise ProviderError(f"unknown provider id: {id_}")
    # A configured real engine that cannot start must fail closed. The fake voice is a
    # development aid, not a production narrator; silently publishing it is the defect
    # this policy exists to prevent. `auto` keeps its documented offline degradation.
    real_ids = [id_ for id_ in ids if id_ in engines]
    explicit_real = bool(real_ids) and not (ids and ids[0] == "fake")
    if explicit_real and not any(not getattr(p, "is_fake", False) for p in providers):
        if not settings.allow_fake_fallback:
            raise ProviderUnavailable(
                "configured TTS provider "
                + ", ".join(repr(id_) for id_ in real_ids)
                + " is unavailable and fake fallback is disabled "
                "(set AAB_ALLOW_FAKE_FALLBACK=1 to override)")
        log.warning("provider.chain.degraded configured provider %s unavailable; "
                    "using the fake voice because AAB_ALLOW_FAKE_FALLBACK is set",
                    ", ".join(real_ids))
    # A missing/unavailable engine degrades to the rest of the chain, then `fake`.
    providers.append(FakeProvider(settings))
    # Dedupe by (id, model); kokoro/fake share id="local" but are distinct engines.
    seen: set[tuple[str, str]] = set()
    out: list[TTSProvider] = []
    for provider in providers:
        key = (provider.id, provider.model_id)
        if key not in seen:
            seen.add(key)
            out.append(provider)
    return out


def _require(cls, settings: Settings) -> TTSProvider:
    try:
        return cls(settings)
    except ProviderUnavailable as exc:
        # Keep the reason (e.g. "GPU requested but CUDA unavailable") for the logs.
        raise ProviderError(str(exc) or "provider is unavailable") from exc


def _instantiate(cls, settings: Settings, label: str | None = None) -> TTSProvider | None:
    try:
        return cls(settings)
    except ProviderError as exc:
        # Keep misconfiguration visible even though `auto` degrades to the fake voice.
        name = label or getattr(cls, "id", None) or getattr(cls, "__name__", str(cls))
        log.warning("provider %s unavailable: %s", name, exc)
        return None


class ProviderRouter:
    """The provider chain as one object: synthesize falls through on provider errors."""

    def __init__(self, chain: list[TTSProvider], *,
                 allow_fake_fallback: bool = False) -> None:
        self._chain = chain
        self._allow_fake_fallback = allow_fake_fallback

    def __len__(self) -> int:
        return len(self._chain)

    def __getattr__(self, name: str) -> Any:
        # Proxy the active provider's attributes: id, model_id, presets, ...
        # (Use __dict__: normal attribute lookup must not recurse.)
        chain = self.__dict__.get("_chain")
        if not chain:
            raise AttributeError(name)
        return getattr(chain[0], name)

    @property
    def chain(self) -> list[TTSProvider]:
        return list(self._chain)

    @property
    def active(self) -> TTSProvider | None:
        return self._chain[0] if self._chain else None

    def validate_text(self, text: str) -> list[str]:
        """Pre-flight the line against the first engine that can check it.

        Validation is about the engine that will speak first: when it cannot read the
        line, the batch must fail visibly instead of falling through to a different
        engine (or the deterministic fake).
        """
        for provider in self._chain:
            validator = getattr(provider, "validate_text", None)
            if validator is not None:
                return validator(text)
        return []

    def synthesize(self, lines, voice):
        return self.synthesize_with_meta(lines, voice).parts

    def synthesize_with_meta(self, lines, voice, *, context: dict | None = None,
                             ) -> SynthesisOutcome:
        """Synthesize and report which engine actually spoke.

        A language no real engine speaks must not be delegated to the deterministic fake
        at the end of the chain: that publishes beeps (or the engine's wrong phonemizer)
        and looks like success. Real engines are still tried, so a chain with a
        language-specific engine keeps its fallback; only the fake is skipped.

        The fake is also skipped after a real engine failed, unless the operator enabled
        ``AAB_ALLOW_FAKE_FALLBACK``. A later real engine in the chain is still tried.
        """
        context = context or {}
        missing = unsupported_languages(self, {line.lang for line in lines})
        attempts: list[ProviderAttempt] = []
        last: ProviderError | None = None
        last_real: ProviderAttempt | None = None
        blocked_fake: TTSProvider | None = None
        for provider in self._chain:
            fake = bool(getattr(provider, "is_fake", False))
            if missing and fake:
                continue
            if fake and last_real is not None and not self._allow_fake_fallback:
                blocked_fake = provider
                log.error(
                    "provider.fallback.blocked job=%s from=%s to=%s code=%s",
                    context.get("job_id"), last_real.provider_id, provider.model_id,
                    last_real.error_code)
                continue
            try:
                parts = provider.synthesize(lines, voice)
            except ProviderError as exc:
                code = getattr(exc, "code", "unknown")
                attempt = ProviderAttempt(
                    provider_id=provider.id, model_id=provider.model_id,
                    fake=fake, error_code=code, message=_safe_message(code))
                attempts.append(attempt)
                last = exc
                log.warning("provider.error job=%s provider=%s model=%s code=%s: %s",
                            context.get("job_id"), provider.id, provider.model_id,
                            code, str(exc)[:300])
                if not fake:
                    last_real = attempt
                continue
            if attempts:
                log.warning("provider.fallback job=%s from=%s to=%s fake=%s",
                            context.get("job_id"), attempts[0].provider_id,
                            provider.id, fake)
            return SynthesisOutcome(
                parts=parts, provider_id=provider.id, model_id=provider.model_id,
                model_version=provider.model_version, attempts=tuple(attempts),
                fallback_used=bool(attempts), fake=fake)
        if missing:
            raise UnsupportedLanguage(
                "No configured speech engine can narrate "
                + ", ".join(repr(code) for code in missing) + ".")
        if blocked_fake is not None:
            source = last_real or ProviderAttempt("", "", False, "unknown",
                                                  _safe_message("unknown"))
            detail = {
                "from": {"id": source.provider_id, "model_id": source.model_id},
                "to": {"id": blocked_fake.id, "model_id": blocked_fake.model_id,
                       "fake": True},
                "reason": {"code": source.error_code,
                           "message": _safe_message(source.error_code)},
            }
            raise FakeFallbackBlocked(
                "fake fallback blocked after " + source.provider_id + " failed; "
                "set AAB_ALLOW_FAKE_FALLBACK=1 only for development",
                detail=detail)
        raise last or ProviderError("no usable providers in the chain")

    def health(self) -> list[dict]:
        return [{"id": provider.id, "model_id": provider.model_id,
                 "model_version": provider.model_version} for provider in self._chain]
