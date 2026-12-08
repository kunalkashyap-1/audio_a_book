"""Standard Ebooks via their public OPDS feed (https://standardebooks.org/opds/all)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from aab_catalogue import (CatalogueAdapter, CatalogueError, EditionRecord,
                          SearchResult, fetch_xml)

ATOM = "http://www.w3.org/2005/Atom"
DC = "http://purl.org/dc/elements/1.1/"
FEED = "https://standardebooks.org/opds/all"


def _entry_id(entry) -> str:
    for tag in (f"{{{DC}}}identifier", f"{{{ATOM}}}id"):
        el = entry.find(tag)
        if el is not None and el.text:
            return el.text.strip()
    for link in entry.findall(f"{{{ATOM}}}link"):
        href = link.get("href")
        if link.get("rel") in ("alternate", "") and href:
            return href.strip()
    return ""


def _entry_title(entry) -> str:
    el = entry.find(f"{{{ATOM}}}title")
    return (el.text or "").strip() if el is not None else ""


def _entry_authors(entry) -> list[str]:
    names = [el.text for el in entry.findall(f"{{{ATOM}}}author/{{{ATOM}}}name")
             if el.text and el.text.strip()]
    if not names:
        names = [el.text for el in entry.findall(f"{{{DC}}}creator")
                 if el.text and el.text.strip()]
    return names


def _entry_languages(entry) -> list[str]:
    return [el.text for el in entry.findall(f"{{{DC}}}language")
            if el.text and el.text.strip()]


def _entry_cover(entry) -> str | None:
    for link in entry.findall(f"{{{ATOM}}}link"):
        href = link.get("href")
        if href and str(link.get("rel", "")).endswith("image"):
            href = href.strip()
            # OPDS hrefs may be relative to the feed origin.
            if href.startswith("/"):
                return f"https://standardebooks.org{href}"
            return href
    return None


def _entry_description(entry) -> str | None:
    for tag in (f"{{{ATOM}}}summary", f"{{{ATOM}}}content", f"{{{DC}}}description"):
        el = entry.find(tag)
        if el is not None and (el.text or "").strip():
            return el.text.strip()
    return None


class StandardEbooks(CatalogueAdapter):
    id = "standardebooks"
    name = "Standard Ebooks"

    def search(self, query: str) -> list[SearchResult]:
        try:
            root = ET.fromstring(fetch_xml(FEED))
        except ET.ParseError as exc:
            raise CatalogueError("standardebooks: invalid feed XML") from exc
        results = []
        for entry in root.findall(f"{{{ATOM}}}entry"):
            title = _entry_title(entry)
            if query and query.lower() not in title.lower():
                continue
            identifier = _entry_id(entry)
            if not identifier:
                continue
            authors = _entry_authors(entry)
            languages = _entry_languages(entry)
            results.append(SearchResult(
                source="standardebooks", identifier=identifier, title=title or "Untitled",
                author=authors[0] if authors else None,
                language=languages[0] if languages else "en",
                rights_basis="public_domain_us", territories=("US",),
                cover_url=_entry_cover(entry),
                description=_entry_description(entry),
            ))
        return results

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        base = identifier.rstrip("/")
        slug = base.rsplit("/", 1)[-1]
        title = slug.replace("-", " ").replace("_", " ").strip().title() or "Untitled"
        return EditionRecord(
            identifier=identifier, title=title, author=None, language="en",
            rights_basis="public_domain_us", territories=("US",),
            source_url=f"{base}/downloads/{slug}.epub",
            source_extension=".epub",
        )
