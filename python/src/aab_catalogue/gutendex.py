"""Project Gutenberg via Gutendex (https://gutendex.com — free, MIT licence)."""

from __future__ import annotations

from urllib.parse import quote

from aab_catalogue import (CatalogueAdapter, EditionRecord, SearchResult, fetch_json)

BASE_URL = "https://gutendex.com"


def _authors(book: dict) -> list[str]:
    return [a.get("name", "") for a in book.get("authors", [])]


def _languages(book: dict) -> list[str]:
    return [code for code in book.get("languages", []) if code]


class Gutendex(CatalogueAdapter):
    id = "gutendex"
    name = "Project Gutenberg (Gutendex)"

    def search(self, query: str) -> list[SearchResult]:
        data = fetch_json(f"{BASE_URL}/books?search={quote(query)}&per_page=50")
        results = []
        for book in data.get("results", []):
            authors = _authors(book)
            languages = _languages(book)
            results.append(SearchResult(
                source="gutendex", identifier=str(book.get("id", "")),
                title=book.get("title") or "Untitled",
                author=authors[0] if authors else None,
                language=languages[0] if languages else "en",
                rights_basis="public_domain_us", territories=("US",),
            ))
        return results

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        data = fetch_json(f"{BASE_URL}/books?id={quote(identifier)}")
        results = data.get("results", [])
        if not results:
            return None
        book = results[0]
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
