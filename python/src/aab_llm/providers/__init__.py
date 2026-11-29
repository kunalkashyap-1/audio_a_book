"""Provider factory: registry-based, plug-and-play LLM providers."""

from __future__ import annotations

import logging

from aab_core import Settings

from ..llama_server import LlamaServerProvider
from ..ollama import OllamaProvider
from ..provider import LLMProvider

log = logging.getLogger("aab.llm.providers")


def ollama_provider(settings: Settings) -> OllamaProvider:
    return OllamaProvider(settings)


def llama_server_provider(settings: Settings) -> LlamaServerProvider:
    return LlamaServerProvider(settings)


def none_provider(settings: Settings) -> None:
    return None


def provider_from_settings(settings: Settings) -> LLMProvider | None:
    """Return an available provider for `settings`, or None when LLM is disabled.

    `AAB_LLM_PROVIDER`:
      - `ollama`        → OllamaProvider (default); returns None when not reachable.
      - `llama_server`  → OpenAI-compatible provider; returns None when not reachable.
      - `auto`          → try Ollama, then llama_server, then None.
      - `none`          → always None (rules-only path).
    """
    mode = (settings.llm_provider or "auto").strip().lower()
    if mode in ("none", "off", ""):
        return None
    if mode in ("auto",):
        for make in (ollama_provider, llama_server_provider):
            provider = make(settings)
            if provider.is_available():
                return provider
        return None
    if mode == "ollama":
        provider = OllamaProvider(settings)
        return provider if provider.is_available() else None
    if mode in ("llama_server", "llama", "openai_compatible", "vllm"):
        provider = LlamaServerProvider(settings)
        return provider if provider.is_available() else None
    log.warning("unknown AAB_LLM_PROVIDER %r; disabling LLM path", settings.llm_provider)
    return None
