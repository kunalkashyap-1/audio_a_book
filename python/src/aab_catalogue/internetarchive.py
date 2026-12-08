"""Internet Archive full-text catalogue (https://archive.org/advancedsearch.php).

Search finds scanned texts; import downloads the plain-text OCR file
(``*_djvu.txt``) from the item, so public-domain works become normal books.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from aab_catalogue import (CatalogueAdapter, EditionRecord, SearchResult, fetch_json)

SEARCH_URL = "https://archive.org/advancedsearch.php"
METADATA_URL = "https://archive.org/metadata/{identifier}"
COVER_URL = "https://archive.org/services/img/{identifier}"
DOWNLOAD_URL = "https://archive.org/download/{identifier}/{name}"

_MARC_LANGUAGES = {
    "eng": "en", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es",
    "ita": "it", "por": "pt", "dut": "nl", "nld": "nl", "rus": "ru", "jpn": "ja",
    "chi": "zh", "zho": "zh", "ara": "ar", "hin": "hi", "pol": "pl", "ukr": "uk",
    "tur": "tr", "swe": "sv", "dan": "da", "fin": "fi", "nor": "no", "cze": "cs",
    "ces": "cs", "rum": "ro", "ron": "ro", "hun": "hu", "gre": "el", "ell": "el",
    "heb": "he", "tha": "th", "kor": "ko", "vie": "vi", "ind": "id",
}


def _first(value):
    """Archive metadata repeats fields as lists; take the first usable entry."""
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _text(value) -> str | None:
    value = _first(value)
    if isinstance(value, dict):
        value = value.get("value")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def catalogue_language(value) -> str:
    """Normalise "eng"/"English"/"en" to a base code; unknown values fall back to en."""
    raw = _text(value)
    if not raw:
        return "en"
    code = raw.lower()
    if code in _MARC_LANGUAGES:
        return _MARC_LANGUAGES[code]
    if len(code) == 2 and code.isalpha():
        return code
    if len(code) > 2:
        return _MARC_LANGUAGES.get(code[:3], "en")
    return "en"


def _solr_escape(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _restricted_collections(value) -> bool:
    collections = {str(item).lower() for item in (value or [])} \
        if isinstance(value, (list, tuple)) else {str(value or "").lower()}
    return bool(collections & {"inlibrary", "printdisabled"})


def _is_restricted(meta: dict) -> bool:
    """Lending-library items look public in search but answer 401 on download."""
    for key in ("access-restricted-item", "access-restricted"):
        value = meta.get(key)
        if value is True or str(value).strip().lower() in {"true", "yes", "1"}:
            return True
    if str(meta.get("is_dark")).lower() == "true":
        return True
    return _restricted_collections(meta.get("collection"))


def _public_text_file(files: list) -> dict | None:
    """The best downloadable plain-text file, ignoring private/restricted entries."""
    usable = [
        entry for entry in files
        if isinstance(entry, dict) and entry.get("name")
        and entry.get("private") not in (True, "true")
    ]
    chosen = next((entry for entry in usable if entry.get("format") == "DjVuTXT"), None)
    if chosen is None:
        chosen = next((entry for entry in usable
                       if str(entry["name"]).endswith(".txt")
                       and not str(entry["name"]).endswith(("_meta.txt", "_chocr.txt"))),
                      None)
    return chosen


def archive_edition(identifier: str, metadata: dict | None = None) -> EditionRecord | None:
    """Turn an archive.org item into an importable edition (plain text preferred).

    Items from the lending library are rejected here rather than failing later with a
    raw HTTP 401 on the file download.
    """
    meta = metadata if metadata is not None else fetch_json(
        METADATA_URL.format(identifier=quote(identifier, safe="")))
    if not meta or _is_restricted(meta):
        return None
    chosen = _public_text_file(meta.get("files") or [])
    if chosen is None:
        return None
    title = _text(meta.get("title")) or identifier
    return EditionRecord(
        identifier=identifier,
        title=title,
        author=_text(meta.get("creator")),
        language=catalogue_language(meta.get("language")),
        rights_basis="public_domain_us",
        territories=("US",),
        description=_text(meta.get("description")),
        source_url=DOWNLOAD_URL.format(identifier=quote(identifier, safe=""),
                                       name=quote(str(chosen["name"]), safe="/")),
        source_extension=".txt",
        cover_url=COVER_URL.format(identifier=quote(identifier, safe="")),
    )


class InternetArchive(CatalogueAdapter):
    id = "internetarchive"
    name = "Internet Archive"

    def search(self, query: str, timeout: float = 20.0) -> list[SearchResult]:
        params = [
            ("q", f"mediatype:texts AND title:({_solr_escape(query)}) "
                  f"AND format:(DjVuTXT)"),
            ("fl[]", "identifier"), ("fl[]", "title"),
            ("fl[]", "creator"), ("fl[]", "language"), ("fl[]", "collection"),
            ("rows", "40"), ("page", "1"), ("output", "json"),
            ("sort[]", "downloads desc"),
        ]
        data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", timeout=timeout)
        docs = ((data or {}).get("response") or {}).get("docs") or []
        results = []
        for doc in docs:
            identifier = _text(doc.get("identifier"))
            # Lending-library items appear in search but their files answer 401.
            if not identifier or _restricted_collections(doc.get("collection")):
                continue
            results.append(SearchResult(
                source=self.id, identifier=identifier,
                title=_text(doc.get("title")) or identifier,
                author=_text(doc.get("creator")),
                language=catalogue_language(doc.get("language")),
                rights_basis="public_domain_us", territories=("US",),
                cover_url=COVER_URL.format(identifier=quote(identifier, safe="")),
            ))
        return results

    def fetch_item(self, identifier: str) -> EditionRecord | None:
        return archive_edition(identifier)

    def discover_latest(self, limit: int = 12,
                        timeout: float = 8.0) -> list[SearchResult]:
        """Recently added public-domain texts, newest first."""
        params = [
            ("q", "mediatype:texts AND collection:gutenberg"),
            ("fl[]", "identifier"), ("fl[]", "title"),
            ("fl[]", "creator"), ("fl[]", "language"),
            ("rows", str(limit)), ("page", "1"), ("output", "json"),
            ("sort[]", "addeddate desc"),
        ]
        data = fetch_json(f"{SEARCH_URL}?{urlencode(params)}", timeout=timeout)
        docs = ((data or {}).get("response") or {}).get("docs") or []
        return [SearchResult(
            source=self.id, identifier=str(doc["identifier"]),
            title=_text(doc.get("title")) or str(doc["identifier"]),
            author=_text(doc.get("creator")),
            language=catalogue_language(doc.get("language")),
            rights_basis="public_domain_us", territories=("US",),
            cover_url=COVER_URL.format(
                identifier=quote(str(doc["identifier"]), safe="")),
        ) for doc in docs if doc.get("identifier")]
