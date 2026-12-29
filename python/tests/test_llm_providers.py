"""Provider factory + provider implementations (aab_llm)."""

from __future__ import annotations

import dataclasses

from aab_core import secretbox
from aab_llm.llama_server import LlamaServerProvider
from aab_llm.ollama import OllamaProvider
from aab_llm.provider import LLMError
from aab_llm.providers import provider_from_settings
from aab_llm.registry import build_provider


def test_provider_none_disables(settings):
    assert provider_from_settings(dataclasses.replace(settings, llm_provider="none")) is None
    assert provider_from_settings(dataclasses.replace(settings, llm_provider="off")) is None


def test_provider_ollama_uses_is_available(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.ollama.OllamaProvider.is_available", lambda self: True)
    provider = provider_from_settings(dataclasses.replace(settings, llm_provider="ollama"))
    assert isinstance(provider, OllamaProvider)

    monkeypatch.setattr("aab_llm.ollama.OllamaProvider.is_available", lambda self: False)
    assert provider_from_settings(dataclasses.replace(settings, llm_provider="ollama")) is None


def test_provider_llama_server(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.llama_server.LlamaServerProvider.is_available", lambda self: True)
    provider = provider_from_settings(dataclasses.replace(
        settings, llm_provider="llama_server", llm_base_url="http://host:8080/v1"))
    assert isinstance(provider, LlamaServerProvider)
    assert provider.base_url == "http://host:8080/v1"

    monkeypatch.setattr("aab_llm.llama_server.LlamaServerProvider.is_available", lambda self: False)
    assert provider_from_settings(dataclasses.replace(
        settings, llm_provider="llama_server", llm_base_url="http://host:8080/v1")) is None


def test_provider_auto_falls_through(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.ollama.OllamaProvider.is_available", lambda self: False)
    monkeypatch.setattr("aab_llm.llama_server.LlamaServerProvider.is_available", lambda self: True)
    provider = provider_from_settings(dataclasses.replace(settings, llm_provider="auto"))
    assert isinstance(provider, LlamaServerProvider)


def _reply(content: str = "ok", reasoning: str = "", tokens: int = 3):
    return ({"choices": [{"message": {"content": content,
                                       "reasoning_content": reasoning},
                          "finish_reason": "stop"}],
             "usage": {"completion_tokens": tokens}}, None)


def test_llama_server_injects_stored_reasoning_knob(settings, monkeypatch):
    provider = LlamaServerProvider(settings, base_url="http://router:8080/v1", model="m",
                                   reasoning_off="thinking_disabled")
    seen: list[dict] = []
    monkeypatch.setattr(provider, "_post",
                        lambda payload, timeout=None: (seen.append(payload), _reply())[1])
    provider.chat([{"role": "user", "content": "hi"}])
    assert seen[0]["thinking"] == {"type": "disabled"}
    assert provider.last_meta["reasoning_off"] == "thinking_disabled"


def test_llama_server_does_not_stack_reasoning_knobs(settings, monkeypatch):
    provider = LlamaServerProvider(settings, base_url="http://router:8080/v1", model="m",
                                   reasoning_off="thinking_disabled")
    seen: list[dict] = []
    monkeypatch.setattr(provider, "_post",
                        lambda payload, timeout=None: (seen.append(payload), _reply())[1])
    provider.chat([{"role": "user", "content": "hi"}],
                  options={"reasoning": {"enabled": False}})
    assert seen[0]["reasoning"] == {"enabled": False}
    assert "thinking" not in seen[0]


def test_probe_reasoning_finds_a_working_knob(settings, monkeypatch):
    provider = LlamaServerProvider(settings, base_url="http://router:8080/v1", model="m")
    seen: list[dict] = []

    def fake_post(payload: dict, timeout=None):
        seen.append(payload)
        if "reasoning_effort" in payload:
            raise LLMError("unsupported field")
        if "reasoning" in payload:
            return _reply(reasoning="thinking", tokens=30)
        if "thinking" in payload:
            return _reply(tokens=4)
        return _reply(tokens=12)

    monkeypatch.setattr(provider, "_post", fake_post)
    report = provider.probe_reasoning()
    assert report["reasoning_off"] == "thinking_disabled"
    assert report["knobs"]["reasoning_effort_none"]["error"] == "LLMError"
    assert report["knobs"]["reasoning_disabled"]["reasoning_chars"] > 0
    assert report["knobs"]["thinking_disabled"]["completion_tokens"] == 4
    assert len(seen) == 5  # baseline + four candidates until the winner


def test_probe_reasoning_explicit_timeout_overrides_admin_cap(settings, monkeypatch):
    provider = LlamaServerProvider(settings, base_url="http://router:8080/v1", model="m")
    timeouts: list[float | None] = []
    monkeypatch.setattr(provider, "_post",
                        lambda payload, timeout=None: (timeouts.append(timeout), _reply())[1])
    provider.probe_reasoning(timeout=45)
    assert timeouts == [45, 45]  # baseline + the first winning knob


def test_parse_json_any_strips_reasoning_blocks() -> None:
    from aab_llm.provider import parse_json_any

    assert parse_json_any(' pass</think>{"a": [[1, 0]]}') == {"a": [[1, 0]]}
    assert parse_json_any('</think>\n{"ok": true}') == {"ok": True}
    assert parse_json_any('Here is the JSON: {"ok": true}') == {"ok": True}


def test_parse_json_any_still_rejects_garbage() -> None:
    import pytest
    from aab_llm.provider import LLMError, parse_json_any

    with pytest.raises(LLMError):
        parse_json_any("not json at all")


def test_registry_passes_stored_reasoning_capability(settings):
    key = secretbox.encrypt("sk-probe", home=settings.home,
                            configured=settings.secrets_key)
    provider = build_provider({
        "kind": "openai_compatible", "base_url": "http://router:8080/v1",
        "default_model": "m", "api_key_enc": key, "timeout_s": 12, "max_tokens": 640,
        "capabilities": {"reasoning_off": "reasoning_effort_none"},
    }, settings, "m")
    assert isinstance(provider, LlamaServerProvider)
    assert provider.reasoning_off == "reasoning_effort_none"
    assert provider.max_tokens == 640
    assert provider.api_key == "sk-probe"
