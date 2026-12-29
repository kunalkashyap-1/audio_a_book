"""Retrying JSON chat client over any LLMProvider."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .provider import LLMAuthError, LLMError, LLMProvider, LLMTruncated, parse_json_any

log = logging.getLogger("aab.llm.client")


class ChatClient:
    """Wraps a provider; `chat_json` retries transient failures and validates JSON."""

    def __init__(self, provider: LLMProvider, guard=None):
        self.provider = provider
        # Called before every provider request (the worker's kill-switch guard).
        self._guard = guard

    @classmethod
    def from_settings(cls, settings):
        from .providers import provider_from_settings
        provider = provider_from_settings(settings)
        return cls(provider) if provider is not None else None

    @property
    def available(self) -> bool:
        return bool(self.provider)

    @property
    def meta(self) -> dict:
        """Diagnostics from the last call: served model, router header, usage."""
        return dict(getattr(self.provider, "last_meta", {}) or {})

    @staticmethod
    def _as_messages(messages):
        """Allow callers to pass a bare prompt string instead of a messages array."""
        if isinstance(messages, str):
            return [{"role": "user", "content": messages}]
        return messages

    def chat(self, messages: list[dict] | str, timeout: float | None = None,
             options: dict | None = None) -> str:
        assert self.provider is not None, "ChatClient requires an available provider"
        if self._guard is not None:
            self._guard()
        return self.provider.chat(self._as_messages(messages), timeout=timeout,
                                  options=options)

    @staticmethod
    def _structured_generic_options(options: dict | None) -> dict:
        """Only wire-safe options for non-Ollama providers on the structured fallback."""
        allowed = {"temperature", "max_tokens", "num_predict", "seed"}
        return {key: value for key, value in (options or {}).items()
                if key in allowed and value is not None}

    def chat_structured(self, messages: list[dict] | str, *,
                        schema: dict | None = None,
                        format: str | None = "schema",
                        timeout: float | None = None,
                        options: dict | None = None,
                        think: bool | None = None) -> Any:
        """Ask for JSON using structured output when the provider supports it.

        Providers with a ``chat_structured`` method (Ollama) receive schema/format/think
        options. Everything else falls back to the ordinary ``chat`` path with only
        generic options: OpenAI-compatible routers must never receive ``response_format``
        or Ollama-only fields such as ``num_ctx``/``num_thread``/``think``. The reply is
        parsed tolerantly by ``parse_json_any``.
        """
        assert self.provider is not None, "ChatClient requires an available provider"
        if self._guard is not None:
            self._guard()
        messages = self._as_messages(messages)
        structured = getattr(self.provider, "chat_structured", None)
        if callable(structured):
            import inspect
            kwargs: dict[str, Any] = {
                "schema": schema, "format": format, "timeout": timeout,
                "options": options, "think": think,
            }
            try:
                params = inspect.signature(structured).parameters
                accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD
                                     for p in params.values())
                if not accepts_kwargs:
                    kwargs = {key: value for key, value in kwargs.items()
                              if key in params}
            except (TypeError, ValueError):
                pass
            try:
                text = structured(messages, **kwargs)
            except LLMAuthError:
                raise
        else:
            text = self.provider.chat(
                messages, timeout=timeout,
                options=self._structured_generic_options(options))
        if isinstance(text, (dict, list)):
            return text
        return parse_json_any(text)

    def chat_json(self, messages: list[dict], retries: int = 2, timeout: float | None = None,
                  options: dict | None = None, token_growth: bool = True) -> Any:
        """Parse a JSON reply, retrying transient failures.

        ``token_growth=False`` stops the truncation retry that raises ``max_tokens``: callers
        that shrink an oversized prompt themselves (chapter attribution) want one attempt,
        not three, when the reply is cut off.
        """
        opts = dict(options or {})
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                text = self.chat(messages, timeout=timeout, options=opts)
                return parse_json_any(text)
            except LLMAuthError:
                # Credentials are wrong; retrying only burns the ingest budget.
                raise
            except LLMTruncated as exc:
                # Small/thinking models spend tokens before the JSON body. Give them room.
                last_exc = exc
                if not token_growth:
                    break
                budget = int(opts.get("max_tokens") or opts.get("num_predict") or 1200)
                opts["max_tokens"] = min(budget * 2, 8000)
                log.info("model output truncated; retrying with max_tokens=%d",
                         opts["max_tokens"])
            except LLMError as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(0.5 * (2 ** attempt))
            except json.JSONDecodeError as exc:  # pragma: no cover - parse_json_any wraps this
                last_exc = LLMError(f"invalid JSON: {exc}")
        raise last_exc  # type: ignore[misc]
