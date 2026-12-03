"""Catalogue connectors: free public-API search over external book catalogue providers.

Provider adapters live in ``aab_catalogue.gutendex`` and ``aab_catalogue.stddev``;
new sources are new modules + a registry entry in ``ADAPTERS``. Nothing here calls
paid vendors.
"""

from __future__ import annotations

import json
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

def fetch_bytes(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "aab-catalogue/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
    except urllib.error.HTTPError as exc:
        raise CatalogueError(f"{url}: HTTP {exc.code}", retryable=exc.code >= 500) from None
    except urllib.error.URLError as exc:
        raise CatalogueError(f"{url}: {exc.reason}") from None
    if not data:
        raise CatalogueError(f"{url}: empty response")
    return data


def fetch_json(url: str) -> Any:
    return json.loads(fetch_bytes(url).decode("utf-8"))


def fetch_xml(url: str) -> str:
    return fetch_bytes(url).decode("utf-8")


# ---------------------------------------------------------------- protocol

class CatalogueAdapter(ABC):
    id: str = ""
    name: str = ""

    @abstractmethod
    def search(self, query: str) -> list[SearchResult]: ...

    @abstractmethod
    def fetch_item(self, identifier: str) -> EditionRecord | None: ...


from . import gutendex, stddev  # noqa: E402  (submodules import names from this package)

ADAPTERS: dict[str, CatalogueAdapter] = {
    "gutendex": gutendex.Gutendex(),
    "standardebooks": stddev.StandardEbooks(),
}


def get_adapter(adapter_id: str) -> CatalogueAdapter | None:
    return ADAPTERS.get(adapter_id)


def search(adapter_id: str, query: str) -> list[SearchResult]:
    adapter = get_adapter(adapter_id)
    if adapter is None:
        raise CatalogueError(f"unknown catalogue adapter: {adapter_id}", status=404)
    return adapter.search(query)
