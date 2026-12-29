"""Ollama provider: local chat/vision model, the default for this stack.

Validated on lfm3-omni:2b (omni model with vision). `is_available()` probes
`GET /api/tags` so a dead server disables the LLM path instantly.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any

from aab_core import Settings

from .provider import LLMError, LLMProvider, LLMTruncated, LLMUnreachable

log = logging.getLogger("aab.llm.ollama")

DEFAULT_OLLAMA_MODEL = "lfm3-omni:2b"


class OllamaProvider(LLMProvider):
    id = "ollama"

    def __init__(self, settings: Settings | None = None, base_url: str | None = None,
                 model: str | None = None, timeout: float | None = None,
                 tags_timeout: float = 10.0):
        st = settings or Settings.load()
        self.base_url = (base_url or st.ollama_base_url or
                         "http://127.0.0.1:11434").rstrip("/")
        self.model = model or st.llm_model or DEFAULT_OLLAMA_MODEL
        self.timeout = timeout if timeout is not None else st.ollama_timeout or 600.0
        self._tags_timeout = tags_timeout
        self.last_meta: dict[str, Any] = {}

    def probe(self) -> tuple[bool, str]:
        try:
            with urllib.request.urlopen(
                    f"{self.base_url}/api/tags", timeout=self._tags_timeout) as res:
                if res.status == 200:
                    return True, ""
        except Exception as exc:  # server not running or slow to start
            log.debug("ollama not available at %s: %s", self.base_url, exc)
        return False, "unreachable"

    def is_available(self) -> bool:
        return self.probe()[0]

    def list_models(self) -> list[str]:
        try:
            with urllib.request.urlopen(
                    f"{self.base_url}/api/tags", timeout=self._tags_timeout) as res:
                data = json.load(res)
            return sorted(str(m.get("name")) for m in data.get("models", []) if m.get("name"))
        except Exception as exc:
            log.debug("ollama model list failed: %s", exc)
            return []

    def context_window(self) -> int | None:
        from .context import ollama_context_window
        return ollama_context_window(self.base_url, self.model,
                                     timeout=self._tags_timeout)

    def _post_chat(self, payload: dict[str, Any], timeout: float | None = None) -> str:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(f"{self.base_url}/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as res:
                if res.status != 200:
                    raise LLMError(f"HTTP {res.status} from ollama /api/chat")
                data = json.load(res)
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
            raise LLMError(f"ollama /api/chat HTTP {exc.code}: {exc.reason} {detail.strip()}") from exc
        except urllib.error.URLError as exc:
            raise LLMUnreachable(
                f"cannot reach ollama at {self.base_url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise LLMUnreachable(
                f"timed out after {timeout or self.timeout}s calling ollama") from exc
        content = (data.get("message") or {}).get("content") or ""
        self.last_meta = {"served_model": data.get("model"),
                          "finish_reason": data.get("done_reason"),
                          "usage": {"prompt_tokens": data.get("prompt_eval_count"),
                                    "completion_tokens": data.get("eval_count")}}
        if data.get("done_reason") == "length":
            raise LLMTruncated("ollama stopped at its output budget (num_predict)")
        if not content:
            raise LLMError("ollama returned an empty response")
        return content

    def chat(self, messages: list[dict], timeout: float | None = None,
             options: dict | None = None) -> str:
        opts = dict(options or {})
        if "max_tokens" in opts:
            opts["num_predict"] = int(opts.pop("max_tokens"))
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": opts,
        }
        return self._post_chat(payload, timeout)

    def chat_structured(self, messages: list[dict], *, schema: dict | None = None,
                        format: str | None = "schema",
                        timeout: float | None = None,
                        options: dict | None = None,
                        think: bool | None = None) -> str:
        """Ollama chat with optional schema/JSON format and reasoning disabled.

        ``format='schema'`` expects ``schema`` and sends the JSON schema as Ollama's
        structured-output ``format``; ``'json'`` asks for JSON mode; ``'prompt'`` sends no
        format field and relies on the prompt. ``think`` is Ollama's top-level flag.
        """
        opts = dict(options or {})
        if "max_tokens" in opts:
            opts["num_predict"] = int(opts.pop("max_tokens"))
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": opts,
        }
        if think is not None:
            payload["think"] = bool(think)
        if format == "schema":
            if schema is not None:
                payload["format"] = schema
        elif format == "json":
            payload["format"] = "json"
        elif isinstance(format, dict):
            payload["format"] = format
        # "prompt"/empty/None: no format field; the prompt requests JSON.
        return self._post_chat(payload, timeout)


def _ollama_base(url: str) -> str:
    base = (url or "http://127.0.0.1:11434").rstrip("/")
    match = re.search(r"/(?:api|v1)(?:/.*)?$", base)
    return base[:match.start()].rstrip("/") if match else base


def _normal_model_names(model: str) -> set[str]:
    names = {model}
    if ":" not in model.rsplit("/", 1)[-1]:
        names.add(model + ":latest")
    return names


def _model_loaded(model: str, names: set[str]) -> bool:
    wanted = _normal_model_names(model)
    for name in names:
        if not isinstance(name, str):
            continue
        if name in wanted or name.rsplit("/", 1)[-1] in wanted:
            return True
        if ":" not in name.rsplit("/", 1)[-1] and name + ":latest" in wanted:
            return True
    return False


def running_models(base_url: str, *, timeout: float = 10.0) -> set[str] | None:
    """Names currently loaded in Ollama, or ``None`` when ``/api/ps`` is unreachable."""
    try:
        with urllib.request.urlopen(
                f"{_ollama_base(base_url)}/api/ps", timeout=timeout) as res:
            data = json.load(res)
        return {str(item.get("name")) for item in data.get("models", [])
                if item.get("name")}
    except Exception as exc:
        log.debug("ollama /api/ps failed: %s", exc)
        return None


def unload_model(base_url: str, model: str, *, timeout: float = 120.0,
                 poll_interval: float = 0.5,
                 request_timeout: float | None = None) -> bool:
    """Ask Ollama to unload ``model`` and wait until ``/api/ps`` no longer lists it.

    Uses ``POST /api/generate`` with ``keep_alive: 0`` then polls ``/api/ps``. The
    timeout bounds the whole wait; a missing model counts as unloaded.
    """
    base = _ollama_base(base_url)
    if request_timeout is None:
        request_timeout = max(1.0, min(float(timeout or 120.0), 120.0))
    try:
        req = urllib.request.Request(
            base + "/api/generate",
            data=json.dumps({"model": model, "keep_alive": 0}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=request_timeout) as res:
            res.read()
    except Exception as exc:
        log.warning("ollama unload request failed for %s: %s", model, exc)
        return False
    deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
    while True:
        try:
            with urllib.request.urlopen(base + "/api/ps", timeout=10) as res:
                data = json.load(res)
            names = {str(item.get("name")) for item in data.get("models", [])
                     if item.get("name")}
            if not _model_loaded(model, names):
                return True
        except Exception:
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log.warning("ollama unload wait timed out for %s", model)
            return False
        time.sleep(min(max(0.01, poll_interval), remaining))
