"""Catalogue connectors: free public-API search over external book catalogue providers.

Provider adapters live in ``aab_catalogue.gutendex`` and ``aab_catalogue.stddev``;
new sources are new modules + a registry entry in ``ADAPTERS``. Nothing here calls
paid vendors.
"""

from __future__ import annotations

import json
import http.client
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from aab_core import AabError


class CatalogueError(AabError):
    code = "catalogue_error"
    status = 502


@dataclass(frozen=True)
class SearchResult:
    source: str
    identifier: str
    title: str
    author: str | None
    language: str
    rights_basis: str
    territories: tuple[str, ...] = ()
    # Optional card metadata: a remote cover image and a short teaser.
    cover_url: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class EditionRecord:
    identifier: str
    title: str
    author: str | None
    language: str
    rights_basis: str
    territories: tuple[str, ...] = ()
    description: str | None = None
    source_url: str | None = None
    source_extension: str = ".txt"
    cover_url: str | None = None


# ---------------------------------------------------------------- fetch helpers

IMAGE_SUFFIX = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                "image/webp": ".webp"}


def sniff_image(data: bytes) -> str | None:
    """Image mime from magic bytes; provider URLs often carry no file extension."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def fetch_bytes(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "aab-catalogue/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
    except urllib.error.HTTPError as exc:
        # 429 (rate limit) and 408 (request timeout) are as transient as a 5xx.
        retryable = exc.code >= 500 or exc.code in (408, 429)
        raise CatalogueError(f"{url}: HTTP {exc.code}", retryable=retryable) from None
    except urllib.error.URLError as exc:
        # Connection refused / DNS failure / connect timeout.
        raise CatalogueError(f"{url}: {exc.reason}") from None
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        # A stalled read surfaces as a bare socket TimeoutError, which urllib does not
        # wrap. Every network failure must stay in the CatalogueError family so callers
        # can degrade gracefully instead of returning a 500.
        raise CatalogueError(f"{url}: {exc or type(exc).__name__}",
                             retryable=True) from None
    if not data:
        raise CatalogueError(f"{url}: empty response")
    return data


def fetch_json(url: str, timeout: float = 20.0) -> Any:
    return json.loads(fetch_bytes(url, timeout=timeout).decode("utf-8"))


def fetch_xml(url: str, timeout: float = 20.0) -> str:
    return fetch_bytes(url, timeout=timeout).decode("utf-8")


# ---------------------------------------------------------------- protocol

class CatalogueAdapter(ABC):
    id: str = ""
    name: str = ""

    @abstractmethod
    def search(self, query: str) -> list[SearchResult]: ...

    @abstractmethod
    def fetch_item(self, identifier: str) -> EditionRecord | None: ...


from . import gutendex, internetarchive, openlibrary, stddev  # noqa: E402

ADAPTERS: dict[str, CatalogueAdapter] = {
    "gutendex": gutendex.Gutendex(),
    "standardebooks": stddev.StandardEbooks(),
    "openlibrary": openlibrary.OpenLibrary(),
    "internetarchive": internetarchive.InternetArchive(),
}


def get_adapter(adapter_id: str) -> CatalogueAdapter | None:
    return ADAPTERS.get(adapter_id)


def search(adapter_id: str, query: str) -> list[SearchResult]:
    adapter = get_adapter(adapter_id)
    if adapter is None:
        raise CatalogueError(f"unknown catalogue adapter: {adapter_id}", status=404)
    return adapter.search(query)


def discover(rail: str, limit: int = 12, timeout: float = 8.0) -> list[SearchResult]:
    """Home-page discovery rails ("hot", "trending", "latest").

    Adapters opt in by defining ``discover_<rail>``; the first one that answers wins.
    A slow or broken provider is skipped so the home page never waits on the internet.
    """
    for adapter in ADAPTERS.values():
        method = getattr(adapter, f"discover_{rail}", None)
        if method is None:
            continue
        try:
            results = method(limit=limit, timeout=timeout)
        except Exception:  # noqa: BLE001 - discovery is best effort by contract
            continue
        if results:
            return results
    return []
