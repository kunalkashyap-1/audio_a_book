"""Provider boundary for local LLMs (chapter detection + character discovery)."""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from typing import Any

log = logging.getLogger("aab.llm.provider")


class LLMError(Exception):
    """Raised when a provider call fails (transport, JSON, or provider error)."""


class LLMAuthError(LLMError):
    """The endpoint rejected our credentials. Retrying cannot help."""


class LLMRateLimited(LLMError):
    """The endpoint (or a router's upstream chain) is throttling us."""


class LLMUnreachable(LLMError):
    """No TCP/HTTP connection to the endpoint."""


class LLMTruncated(LLMError):
    """The model hit its output budget; retry with a larger one."""


def _strip_fence(text: str) -> str:
    """Remove ``` fences and leading/trailing prose markers some models add."""
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_json_any(text: str) -> Any:
    """Parse the model's reply as JSON (bare object, or fenced block)."""
    try:
        return json.loads(_strip_fence(text))
    except json.JSONDecodeError as exc:
        raise LLMError(f"model did not return valid JSON: {exc}") from exc


def _http_json(url: str, payload: dict | None = None, headers: dict | None = None,
               timeout: float = 30.0, method: str = "POST") -> Any:
    body = json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=body if method == "POST" else None,
                                 method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        if res.status != 200:
            raise LLMError(f"HTTP {res.status} from {url}")
        return json.load(res)


class LLMProvider:
    """Protocol implemented by chat providers (Ollama, llama.cpp server, ...)."""

    id: str = "none"
    timeout: float = 120.0

    def is_available(self) -> bool:
        """True when the provider is configured and reachable. Cheap: used at ingest start."""
        return False

    def chat(self, messages: list[dict], timeout: float | None = None,
             options: dict | None = None) -> str:
        """Return the model's assistant message content as a string."""
        raise NotImplementedError

    def chat_json(self, messages: list[dict], timeout: float | None = None,
                  options: dict | None = None) -> Any:
        """`chat` + `parse_json_any`; raises LLMError on transport or JSON errors."""
        return parse_json_any(self.chat(messages, timeout=timeout, options=options))

    def image_messages(self, prompt: str, image_b64: str,
                       mime: str = "image/png") -> list[dict]:
        """Build a vision request in this provider's native wire format."""
        return [{"role": "user", "content": prompt, "images": [image_b64]}]

    def list_models(self) -> list[str]:
        """Model ids offered by this endpoint (best effort; empty when unsupported)."""
        return []

    def context_window(self) -> int | None:
        """Usable input context in tokens, or None when the endpoint does not say."""
        return None
