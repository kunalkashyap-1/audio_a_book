"""OpenAI-compatible chat provider (llama.cpp, vLLM, LM Studio, FreeLLMAPI, ...).

The admin-managed provider registry builds these with explicit arguments; the
``AAB_LLM_*`` environment variables are only bootstrap values now. The adapter deliberately
never sends ``response_format``: some routers reject it or silently ignore it (a real router
answered 502 / ``format_ignored`` when asked), so JSON is requested in the prompt and parsed
tolerantly instead.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from aab_core import Settings

from .provider import (LLMAuthError, LLMError, LLMProvider, LLMRateLimited,
                       LLMTruncated, LLMUnreachable)

log = logging.getLogger("aab.llm.openai_compatible")

# OpenAI-compatible servers disagree about how to disable a reasoning model's chain of
# thought. Sending an unsupported field can be a hard 400, so the adapter sends only the
# knob discovered by ``probe_reasoning()`` and stored on the provider row.
REASONING_KNOBS: dict[str, dict[str, Any]] = {
    "reasoning_effort_none": {"reasoning_effort": "none"},
    "reasoning_effort_minimal": {"reasoning_effort": "minimal"},
    "reasoning_disabled": {"reasoning": {"enabled": False}},
    "thinking_disabled": {"thinking": {"type": "disabled"}},
    "chat_template_no_thinking": {"chat_template_kwargs": {"enable_thinking": False}},
}
_PROBE_PROMPT = "Reply with exactly: ok"


class LlamaServerProvider(LLMProvider):
    id = "llama_server"

    def __init__(self, settings: Settings | None = None, base_url: str | None = None,
                 model: str | None = None, api_key: str | None = None,
                 timeout: float | None = None, tags_timeout: float = 5.0,
                 max_tokens: int | None = None, reasoning_off: str | None = None):
        st = settings or Settings.load()
        self.base_url = (base_url or st.llm_base_url or "http://127.0.0.1:8080/v1").rstrip("/")
        self.model = model or st.llm_model or "aab-model"
        self.api_key = api_key or ""
        self.timeout = timeout if timeout is not None else 90.0
        self.max_tokens = int(max_tokens or 1200)
        self._tags_timeout = tags_timeout
        self.reasoning_off = reasoning_off if reasoning_off in REASONING_KNOBS else None
        # Populated by the last call: served model, router header, finish reason, usage.
        self.last_meta: dict[str, Any] = {}

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def probe(self) -> tuple[bool, str]:
        """``(ok, error_class)``; ``auth`` is never treated as a transient failure."""
        for url in (f"{self.base_url}/models", f"{self.base_url}/../health"):
            try:
                req = urllib.request.Request(url, method="GET", headers=self._headers())
                with urllib.request.urlopen(req, timeout=self._tags_timeout) as res:
                    if res.status == 200:
                        return True, ""
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    log.error("provider %s rejected the stored API key (HTTP %s)",
                              self.base_url, exc.code)
                    return False, "auth"
                continue
            except Exception as exc:
                log.debug("provider %s not available at %s: %s", self.base_url, url, exc)
                return False, "unreachable"
        return False, "unreachable"

    def is_available(self) -> bool:
        return self.probe()[0]

    def context_window(self) -> int | None:
        from .context import llamacpp_props_context, openai_context_window
        return (llamacpp_props_context(self.base_url, headers=self._headers(),
                                       timeout=self._tags_timeout)
                or openai_context_window(self.base_url, self.model,
                                         headers=self._headers(),
                                         timeout=self._tags_timeout))

    def list_models(self) -> list[str]:
        try:
            req = urllib.request.Request(f"{self.base_url}/models", headers=self._headers())
            with urllib.request.urlopen(req, timeout=self._tags_timeout) as res:
                data = json.load(res)
            items = data.get("data", data) if isinstance(data, dict) else data
            return sorted({str(item.get("id")) for item in items
                           if isinstance(item, dict) and item.get("id")})
        except Exception as exc:
            log.debug("model list failed for %s: %s", self.base_url, exc)
            return []

    def _post(self, payload: dict, timeout: float | None = None
              ) -> tuple[dict, str | None]:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(f"{self.base_url}/chat/completions",
                                     data=body, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as res:
                if res.status != 200:
                    raise LLMError(f"HTTP {res.status} from /v1/chat/completions")
                data = json.load(res)
                routed_via = res.headers.get("X-Routed-Via")
        except urllib.error.HTTPError as exc:
            detail = ""
            if hasattr(exc, "read"):
                detail = exc.read()[:500].decode("utf-8", errors="replace")
            message = (f"HTTP {exc.code} from {self.base_url}/chat/completions: "
                       f"{exc.reason} {detail.strip()}")
            if exc.code in (401, 403):
                raise LLMAuthError(message) from exc
            if exc.code == 429:
                raise LLMRateLimited(message) from exc
            raise LLMError(message) from exc
        except urllib.error.URLError as exc:
            raise LLMUnreachable(
                f"cannot reach {self.base_url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise LLMUnreachable(
                f"timed out after {timeout or self.timeout}s calling {self.base_url}") from exc
        return data, routed_via

    def _apply_reasoning(self, payload: dict) -> None:
        """Add the stored reasoning-off knob, unless the caller set one explicitly."""
        if not self.reasoning_off:
            return
        # Any known knob in the payload means the caller made this decision; stacking two
        # vendor-specific fields is a reliable way to get a 400 from a router.
        if any(key in payload for fragment in REASONING_KNOBS.values()
               for key in fragment):
            return
        payload.update(REASONING_KNOBS[self.reasoning_off])

    @staticmethod
    def _message_meta(data: dict) -> tuple[str, str, str | None, dict]:
        choice = data["choices"][0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        return content, str(reasoning), choice.get("finish_reason"), data.get("usage") or {}

    def chat(self, messages: list[dict], timeout: float | None = None,
             options: dict | None = None) -> str:
        opts = dict(options or {})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "temperature": opts.pop("temperature", 0),
        }
        # Ollama calls pass num_predict; the OpenAI wire calls it max_tokens.
        if "num_predict" in opts:
            payload["max_tokens"] = int(opts.pop("num_predict"))
        else:
            payload["max_tokens"] = int(opts.pop("max_tokens", self.max_tokens))
        payload.update(opts)
        self._apply_reasoning(payload)
        data, routed_via = self._post(payload, timeout)
        try:
            content, reasoning, finish, usage = self._message_meta(data)
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("provider returned no choices") from exc
        self.last_meta = {
            "served_model": data.get("model"),
            "routed_via": routed_via,
            "finish_reason": finish,
            "usage": usage,
            "reasoning_chars": len(reasoning),
            "reasoning_off": self.reasoning_off,
        }
        if finish == "length":
            raise LLMTruncated(
                f"model stopped at its output budget ({payload['max_tokens']} tokens)")
        if not content:
            raise LLMError("provider returned an empty response")
        return content

    def probe_reasoning(self, timeout: float | None = None) -> dict:
        """Discover a working reasoning-off knob and return a redacted report.

        A knob is accepted only when the answer is non-empty, no ``reasoning_content`` is
        emitted, and the completion is not larger than the unmodified baseline.
        """
        # The admin button uses the short default cap so a slow provider cannot hang the
        # page. An explicit timeout (maintenance scripts) deliberately overrides it.
        call_timeout = timeout if timeout is not None else min(self.timeout, 20.0)
        base: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": _PROBE_PROMPT}],
            "stream": False,
            "temperature": 0,
            "max_tokens": 48,
        }
        report: dict[str, Any] = {"knobs": {}, "reasoning_off": None}

        def measure(payload: dict) -> dict:
            data, _ = self._post(payload, call_timeout)
            content, reasoning, finish, usage = self._message_meta(data)
            return {
                "ok": bool(content.strip()) and finish != "length",
                "completion_tokens": (usage or {}).get("completion_tokens"),
                "reasoning_chars": len(reasoning),
            }

        try:
            report["baseline"] = measure(base)
        except LLMAuthError:
            raise
        except Exception as exc:
            report["baseline"] = {"ok": False, "error": type(exc).__name__}
        baseline = report["baseline"]
        baseline_tokens = baseline.get("completion_tokens") if baseline.get("ok") else None

        for name, fragment in REASONING_KNOBS.items():
            try:
                result = measure({**base, **fragment})
            except LLMAuthError:
                raise
            except Exception as exc:
                report["knobs"][name] = {"ok": False, "error": type(exc).__name__}
                continue
            report["knobs"][name] = result
            if not result["ok"]:
                continue
            tokens = result.get("completion_tokens")
            cheaper = baseline_tokens is None or tokens is None or tokens <= baseline_tokens
            if result["reasoning_chars"] == 0 and cheaper:
                report["reasoning_off"] = name
                break
        return report

    def image_messages(self, prompt: str, image_b64: str,
                       mime: str = "image/png") -> list[dict]:
        return [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ]}]
