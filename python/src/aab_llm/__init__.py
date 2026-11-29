"""Local LLM helpers for ingest: pluggable chat providers and OCR.

Chapter detection and character discovery talk to an LLM through the `LLMProvider`
protocol (`aab_llm/provider.py`). Implementations ship for Ollama (local, default)
and llama.cpp / vLLM / LM Studio (OpenAI-compatible, `aab_llm/llama_server.py`);
adding a provider is a subclass plus one line in the registry.

The rest of this package is pipeline logic: OCR of scanned PDFs, windowed
chapter identification, and character discovery (with a web-search base set).
"""

from aab_llm.attribution import (PROMPT_VERSION, Outcome, attribute_chapter,
                                 build_cast, parse_assignments, pack_windows)
from aab_llm.provider import LLMError, LLMProvider, parse_json_any

__all__ = ["LLMError", "LLMProvider", "Outcome", "PROMPT_VERSION", "attribute_chapter",
           "build_cast", "pack_windows", "parse_assignments", "parse_json_any"]
