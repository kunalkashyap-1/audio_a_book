"""Project Gutenberg via Gutendex (https://gutendex.com — free, MIT licence)."""

from __future__ import annotations

from urllib.parse import quote

from aab_catalogue import (CatalogueAdapter, EditionRecord, SearchResult, fetch_json)

BASE_URL = "https://gutendex.com"


def _authors(book: dict) -> list[str]:
    return [a.get("name", "") for a in book.get("authors", [])]


def _languages(book: dict) -> list[str]:
    return [code for code in book.get("languages", []) if code]


def _cover(book: dict) -> str | None:
    formats = book.get("formats") or {}
    return formats.get("image/jpeg") or next(
        (url for key, url in formats.items() if key.startswith("image/") and url), None)


def _teaser(book: dict) -> str | None:
    summaries = book.get("summaries") or []
    if summaries:
        return summaries[0]
    return book.get("summary")


def _result(book: dict) -> SearchResult:
    authors = _authors(book)
    languages = _languages(book)
    return SearchResult(
        source="gutendex", identifier=str(book.get("id", "")),
        title=book.get("title") or "Untitled",
        author=authors[0] if authors else None,
        language=languages[0] if languages else "en",
        rights_basis="public_domain_us", territories=("US",),
        cover_url=_cover(book), description=_teaser(book),
    )


def _has_text(book: dict) -> bool:
    """Only editions with a text file can become audiobooks."""
    return any(key.startswith("text/plain") or key.endswith(".txt")
               for key in (book.get("formats") or {}))


class Gutendex(CatalogueAdapter):
    id = "gutendex"
    name = "Project Gutenberg (Gutendex)"

    def search(self, query: str, timeout: float = 30.0) -> list[SearchResult]:
        data = fetch_json(f"{BASE_URL}/books/?search={quote(query)}&per_page=50",
                          timeout=timeout)
        return [_result(book) for book in data.get("results", []) if _has_text(book)]

    def _browse(self, sort: str, limit: int, timeout: float) -> list[SearchResult]:
        data = fetch_json(f"{BASE_URL}/books/?sort={quote(sort)}", timeout=timeout)
        return [_result(book) for book in data.get("results", [])
                if _has_text(book)][:limit]

    def discover_hot(self, limit: int = 12, timeout: float = 8.0) -> list[SearchResult]:
        """Most downloaded Gutenberg titles."""
        return self._browse("popular", limit, timeout)

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        # Gutendex filters by ``ids``; ``id`` is not a supported parameter and answers
        # 503 or hangs. The trailing slash is canonical (no 301 round trip). The API
        # is occasionally slow, so a background import gets a longer timeout.
        data = fetch_json(f"{BASE_URL}/books/?ids={quote(identifier)}", timeout=30.0)
        results = data.get("results", [])
        if not results:
            return None
        book = next((entry for entry in results
                     if str(entry.get("id", "")) == identifier), results[0])
        authors = _authors(book)
        languages = _languages(book)
        source_url = None
        for key, url in (book.get("formats") or {}).items():
            if key.startswith("text/plain") or key.endswith(".txt"):
                source_url = url
                break
        formats = book.get("formats") or {}
        cover_url = formats.get("image/jpeg")
        if not cover_url:
            cover_url = next((url for key, url in formats.items()
                              if key.startswith("image/") and url), None)
        return EditionRecord(
            identifier=identifier,
            title=book.get("title") or "Untitled",
            author=authors[0] if authors else None,
            language=languages[0] if languages else "en",
            rights_basis="public_domain_us", territories=("US",),
            description=book.get("summary"),
            source_url=source_url,
            source_extension=".txt",
            cover_url=cover_url,
        )
