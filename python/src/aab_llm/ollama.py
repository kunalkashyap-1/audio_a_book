"""Ollama provider: local chat/vision model, the default for this stack.

Validated on lfm3-omni:2b (omni model with vision). `is_available()` probes
`GET /api/tags` so a dead server disables the LLM path instantly.
"""

from __future__ import annotations

import base64
import json
import logging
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
