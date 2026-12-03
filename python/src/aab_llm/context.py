"""Resolve an LLM's usable input context without asking the admin to know the model.

Four sources are tried in order, cheapest/most authoritative first:

1. the provider row's explicit ``context_window`` (admin override),
2. a runtime query to the provider itself (Ollama ``/api/show`` + ``/api/ps``,
   llama.cpp ``/props``, OpenAI-compatible ``/v1/models`` metadata),
3. a small model-family registry (``llama3``, ``qwen``, ``gpt-4o``, ...),
4. the conservative ``Settings.attribution_context_tokens`` fallback.

A wrong guess is expensive: some servers silently truncate an oversized prompt instead
of failing. Ollama in particular defaults ``num_ctx`` far below the model's trained
context, so its discovery deliberately clamps to the runtime value it can prove.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from aab_core import Settings

log = logging.getLogger("aab.llm.context")

MIN_CONTEXT = 512
MAX_CONTEXT = 4_000_000
_PROBE_TTL = 60.0
_CACHE: dict[tuple[str, str], tuple[float, int | None]] = {}

# Conservative, family-level hints. Local runtimes usually serve less than the training
# maximum, so these are deliberately modest; a provider probe always wins.
MODEL_CONTEXT_HINTS: list[tuple[re.Pattern, int]] = [
    (re.compile(r"gpt-4\.1|gpt-4o|\bo[134]\b"), 128_000),
    (re.compile(r"gpt-3\.5"), 16_384),
    (re.compile(r"claude"), 200_000),
    (re.compile(r"gemini"), 1_000_000),
    (re.compile(r"deepseek"), 32_768),
    (re.compile(r"qwen"), 32_768),
    (re.compile(r"mixtral|mistral"), 32_768),
    (re.compile(r"llama[ _-]?3"), 8_192),
    (re.compile(r"llama[ _-]?2"), 4_096),
    (re.compile(r"gemma"), 8_192),
    (re.compile(r"phi-?4"), 16_384),
    (re.compile(r"phi"), 4_096),
    (re.compile(r"lfm"), 4_096),
]


def _clamp(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < MIN_CONTEXT:
        return None
    return max(MIN_CONTEXT, min(MAX_CONTEXT, number))


def _hint(model: str) -> int | None:
    name = (model or "").casefold()
    for pattern, tokens in MODEL_CONTEXT_HINTS:
        if pattern.search(name):
            return tokens
    return None


def _cached(key: tuple[str, str], probe, guard=None) -> int | None:
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _PROBE_TTL:
        return hit[1]
    try:
        if guard is not None:
            guard()
        value = _clamp(probe())
    except Exception as exc:  # discovery is best effort, never fatal
        log.debug("context probe %s failed: %s", key, exc)
        value = None
    _CACHE[key] = (now, value)
    return value


def resolve_context_window(row: dict, provider: Any, settings: Settings,
                           model: str | None = None, guard=None) -> tuple[int, str]:
    """Return ``(tokens, source)`` for the provider that will serve this call."""
    override = _clamp(row.get("context_window"))
    if override:
        return override, "config"

    model_name = model or str(row.get("default_model") or "")
    key = (str(row.get("id") or ""), model_name)
    discovered = _cached(
        key, lambda: provider.context_window() if hasattr(provider, "context_window") else None,
        guard=guard)
    if discovered:
        return discovered, "provider"

    hinted = _hint(model_name)
    if hinted:
        return hinted, "model"

    fallback = _clamp(settings.attribution_context_tokens) or 4096
    return fallback, "fallback"


# Ollama's own default when neither the Modelfile nor /api/ps proves a larger window.
OLLAMA_SAFE_CONTEXT = 4096


def ollama_context_window(base_url: str, model: str, timeout: float = 5.0) -> int | None:
    """Prove Ollama's runtime context, or return None.

    ``/api/ps`` reports the window of the loaded instance. ``/api/show`` exposes a
    ``num_ctx`` parameter when the Modelfile sets one. The trained ``context_length`` is
    only a cap: returning it verbatim would let Ollama silently truncate the prompt.
    """
    import json
    import urllib.request

    def post(path: str, payload: dict) -> Any:
        req = urllib.request.Request(
            f"{base_url}{path}", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.load(res)

    def get(path: str) -> Any:
        with urllib.request.urlopen(f"{base_url}{path}", timeout=timeout) as res:
            return json.load(res)

    try:
        running = get("/api/ps")
        for item in running.get("models", []) or []:
            name = str(item.get("name") or item.get("model") or "")
            if name and (name == model or name.split(":")[0] == model.split(":")[0]):
                value = _clamp(item.get("context_length"))
                if value:
                    return value
    except Exception as exc:
        log.debug("ollama /api/ps failed: %s", exc)

    try:
        info = post("/api/show", {"model": model})
    except Exception as exc:
        log.debug("ollama /api/show failed: %s", exc)
        return None

    parameters = info.get("parameters") or ""
    if isinstance(parameters, str):
        match = re.search(r"\bnum_ctx\s+(\d+)", parameters)
        if match:
            value = _clamp(match.group(1))
            if value:
                return value

    model_info = info.get("model_info") or {}
    trained = next((value for key, value in model_info.items()
                    if str(key).endswith(".context_length")), None)
    trained = _clamp(trained)
    if trained:
        # Without an explicit num_ctx the server uses its own default. Never claim more
        # than the conservative runtime floor, or the prompt can be truncated in silence.
        return min(trained, OLLAMA_SAFE_CONTEXT)
    return None


def openai_context_window(base_url: str, model: str, headers: dict | None = None,
                          timeout: float = 5.0) -> int | None:
    """Read context metadata from ``/v1/models`` when the endpoint publishes it.

    llama.cpp exposes ``meta.n_ctx_train``/``meta.n_ctx``; OpenRouter-style routers expose
    ``context_length``. Plain OpenAI does not publish it, so this returns None there and
    the model registry takes over.
    """
    import json
    import urllib.request

    req = urllib.request.Request(f"{base_url}/models", headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        data = json.load(res)  # the with-block closes the connection
    raw = data.get("data", data) if isinstance(data, dict) else data
    items = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    if not items:
        return None
    fallback: int | None = None
    for item in items:
        item_id = str(item.get("id") or "")
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        found = next((value for value in (
            _clamp(item.get("context_length")), _clamp(item.get("max_context_length")),
            _clamp(item.get("loaded_context_length")), _clamp(meta.get("n_ctx")),
            _clamp(meta.get("n_ctx_train"))) if value), None)
        if found is None:
            continue
        if item_id == model:
            return found
        if fallback is None:
            fallback = found
    # A route configured as "auto" (or a single-model endpoint) will not name the served
    # model in /v1/models, so the only listed window is still useful.
    if fallback is not None and (model in {"", "auto"} or len(items) == 1):
        return fallback
    return None


def llamacpp_props_context(base_url: str, headers: dict | None = None,
                           timeout: float = 5.0) -> int | None:
    """llama.cpp's ``/props`` is served at the server root, not under ``/v1``."""
    import json
    import urllib.request

    root = base_url[:-3] if base_url.endswith("/v1") else base_url
    for url in (f"{root}/props", f"{base_url}/props"):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                data = json.load(res)
        except Exception:
            continue
        settings = data.get("default_generation_settings") or {}
        for value in (settings.get("n_ctx"), data.get("n_ctx"),
                      settings.get("n_ctx_train")):
            found = _clamp(value)
            if found:
                return found
    return None
