"""Open Library (https://openlibrary.org) metadata and trending discovery.

Search returns work keys. Importing a work resolves one of its editions on archive.org
and downloads the plain-text OCR file from there.
"""

from __future__ import annotations

import dataclasses
from urllib.parse import quote, urlencode

from aab_catalogue import (CatalogueAdapter, EditionRecord, SearchResult, fetch_json)
from aab_catalogue.internetarchive import archive_edition, catalogue_language

SEARCH_URL = "https://openlibrary.org/search.json"
TRENDING_URL = "https://openlibrary.org/trending/daily.json"
EDITIONS_URL = "https://openlibrary.org/works/{key}/editions.json"
WORK_URL = "https://openlibrary.org/works/{key}.json"
AUTHOR_URL = "https://openlibrary.org{key}.json"
ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
FIELDS = ("key,title,author_name,language,first_publish_year,cover_i,first_sentence,"
          "public_scan_b,ebook_access,ia")


def _work_key(value: str | None) -> str | None:
    key = (value or "").strip().rsplit("/", 1)[-1]
    return key or None


def _work_metadata(
        key: str) -> tuple[str | None, str | None, str | None, int | None]:
    """Title, first author, description and cover id of a work; all best effort.

    Archive.org metadata is often empty for scanned items (a bare ``bwb_…`` id), so
    the Open Library record is what gives an imported book a real name.
    """
    try:
        work = fetch_json(WORK_URL.format(key=quote(key)))
    except Exception:  # noqa: BLE001 - metadata must never fail an import
        return None, None, None, None
    title = work.get("title")
    description = work.get("description")
    if isinstance(description, dict):
        description = description.get("value")
    covers = [cover for cover in (work.get("covers") or []) if cover and cover > 0]
    author = None
    authors = work.get("authors") or []
    if authors:
        author_key = (authors[0].get("author") or {}).get("key")
        if author_key:
            try:
                author = fetch_json(AUTHOR_URL.format(key=author_key)).get("name")
            except Exception:  # noqa: BLE001 - best effort
                author = None
    return title, author, description, (covers[0] if covers else None)


def _archive_identifiers(key: str, limit: int = 10) -> list[str]:
    """Archive.org text items linked to an Open Library work, most downloaded first.

    The editions endpoint often lists only restricted scans while archive.org holds a
    public copy linked to the work, so this is the second chance before giving up.
    """
    params = [("q", f"openlibrary_work:{key} AND mediatype:texts"),
              ("fl[]", "identifier"), ("rows", str(limit)),
              ("sort[]", "downloads desc"), ("output", "json")]
    try:
        data = fetch_json(f"{ARCHIVE_SEARCH_URL}?{urlencode(params)}")
    except Exception:  # noqa: BLE001 - best effort after the editions path failed
        return []
    docs = ((data or {}).get("response") or {}).get("docs") or []
    return [str(doc["identifier"]) for doc in docs if doc.get("identifier")]


def _with_metadata(record, *, title: str | None, author: str | None,
                   description: str | None, cover_id: int | None):
    """Fill an archive record from the richer Open Library work/edition metadata."""
    if title and record.title == record.identifier:
        record = dataclasses.replace(record, title=title)
    if not record.author and author:
        record = dataclasses.replace(record, author=author)
    if not record.description and description:
        record = dataclasses.replace(record, description=description)
    if cover_id:
        # A real Open Library cover beats the tiny archive thumbnail.
        record = dataclasses.replace(
            record, cover_url=f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg")
    return record


class OpenLibrary(CatalogueAdapter):
    id = "openlibrary"
    name = "Open Library"

    def _results(self, data: dict | None) -> list[SearchResult]:
        results = []
        for doc in (data or {}).get("docs", []):
            key = _work_key(doc.get("key"))
            # Only works with a publicly readable scan can be imported; lending-only
            # and print-disabled editions would fail after the user clicked Import.
            if (not key or not doc.get("public_scan_b")
                    or doc.get("ebook_access") != "public" or not doc.get("ia")):
                continue
            sentences = doc.get("first_sentence") or []
            cover = doc.get("cover_i")
            results.append(SearchResult(
                source=self.id, identifier=key,
                title=doc.get("title") or "Untitled",
                author=(doc.get("author_name") or [None])[0],
                language=catalogue_language(doc.get("language")),
                rights_basis="public_domain_us", territories=("US",),
                cover_url=f"https://covers.openlibrary.org/b/id/{cover}-M.jpg"
                if cover else None,
                description=sentences[0] if sentences else None,
            ))
        return results

    def search(self, query: str, timeout: float = 20.0) -> list[SearchResult]:
        params = [("q", query), ("limit", "50"), ("fields", FIELDS)]
        data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", timeout=timeout)
        return self._results(data)

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        # A bare archive.org id is also accepted, so older links keep working.
        if not identifier.startswith(("OL", "W")):
            return archive_edition(identifier)
        key = _work_key(identifier)
        if not key:
            return None
        editions = fetch_json(
            f"{EDITIONS_URL.format(key=quote(key))}?limit=100")
        entries = [entry for entry in (editions or {}).get("entries", [])
                   if entry.get("ocaid")]
        work = _work_metadata(key) if entries else (None, None, None, None)
        work_title, work_author, work_description, work_cover = work
        for entry in entries:
            record = archive_edition(entry["ocaid"])
            if record is None:
                continue
            # The scanned item's own metadata is often empty; fill it from the
            # edition/work record rather than showing an archive identifier.
            covers = [cover for cover in (entry.get("covers") or [])
                      if cover and cover > 0]
            return _with_metadata(
                record, title=entry.get("title") or work_title,
                author=work_author, description=work_description,
                cover_id=covers[0] if covers else work_cover)

        # No importable edition record: archive.org may still hold a public scan
        # linked to the work (the editions endpoint hides some of them).
        archive_ids = _archive_identifiers(key)
        if not archive_ids:
            return None
        work_title, work_author, work_description, work_cover = (
            work if entries else _work_metadata(key))
        for archive_id in archive_ids:
            record = archive_edition(archive_id)
            if record is not None:
                return _with_metadata(record, title=work_title or record.title,
                                      author=work_author,
                                      description=work_description,
                                      cover_id=work_cover)
        return None

    def discover_trending(self, limit: int = 12,
                          timeout: float = 8.0) -> list[SearchResult]:
        # Trending mixes mostly lending titles, so read a wider pool before filtering.
        data = fetch_json(f"{TRENDING_URL}?limit=50", timeout=timeout)
        results = []
        for work in (data or {}).get("works", []):
            key = _work_key(work.get("key"))
            # Only publicly readable works can be imported here.
            if not key or work.get("ebook_access") != "public":
                continue
            results.append(SearchResult(
                source=self.id, identifier=key,
                title=work.get("title") or "Untitled",
                author=(work.get("author_name") or [None])[0],
                language="en",
                rights_basis="public_domain_us", territories=("US",),
                cover_url=f"https://covers.openlibrary.org/b/id/{work['cover_i']}-M.jpg"
                if work.get("cover_i") else None,
            ))
            if len(results) >= limit:
                break
        return results

    def discover_latest(self, limit: int = 12,
                        timeout: float = 8.0) -> list[SearchResult]:
        """Newest publicly readable scans, so the rail stays importable."""
        params = [("q", "public_scan_b:true AND ebook_access:public"),
                  ("sort", "new"),
                  ("limit", str(limit * 5)), ("fields", FIELDS)]
        data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", timeout=timeout)
        return self._results(data)[:limit]
