"""Catalogue search and import: unified public search across enabled connectors."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlparse

from sqlalchemy import Engine

import aab_catalogue
import aab_db as db
from aab_core import AabError, InvalidInput, NotFound, Settings, ensure_media_bytes
from services.api.dependencies import Caller
from services.api.services import quota as quota_service

log = logging.getLogger("aab.catalogue")

# Only these public providers may be reached by the cover proxy: it must never
# become a general-purpose fetcher for the host's network.
COVER_HOSTS = ("covers.openlibrary.org", "archive.org", "gutenberg.org",
               "standardebooks.org")
COVER_MAX_BYTES = 4 * 1024 * 1024
COVER_MAX_REDIRECTS = 3
_COVER_SUFFIX = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                "image/webp": ".webp"}


def _actor(caller: Caller) -> str:
    return f"user:{caller.user_id}" if caller.user_id else "operator"


def cover_proxy_path(url: str) -> str:
    return f"/api/v1/catalogue/cover?url={quote(url, safe='')}"


def _result(result: aab_catalogue.SearchResult) -> dict:
    adapter = aab_catalogue.get_adapter(result.source)
    description = (result.description or "").strip() or None
    if description and len(description) > 300:
        description = description[:297].rsplit(" ", 1)[0] + "…"
    return {"source": result.source,
            "source_name": adapter.name if adapter else result.source,
            "identifier": result.identifier, "title": result.title,
            "author": result.author, "language": result.language,
            "rights_basis": result.rights_basis,
            # Same-origin proxy: browsers never contact the providers, whose cover
            # URLs redirect to hosts that are unreachable (or CSP-blocked) for users.
            "cover_url": cover_proxy_path(result.cover_url) if result.cover_url else None,
            "description": description}


def _allowed_cover_host(host: str) -> bool:
    host = host.lower().strip(".")
    return any(host == allowed or host.endswith(f".{allowed}")
               for allowed in COVER_HOSTS)


def _assert_public_host(host: str) -> None:
    """Reject loopback/private targets, including via DNS, before connecting."""
    if not host:
        raise InvalidInput("That cover address is not valid.")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise InvalidInput("That cover could not be reached.") from None
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:  # pragma: no cover - getaddrinfo returns literals
            continue
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_multicast
                or address.is_unspecified):
            raise InvalidInput("That cover address is not allowed.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface redirects as HTTPError so every hop can be validated first."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _open_cover(url: str, timeout: float = 10.0) -> bytes:
    """Fetch a cover, validating the host and every redirect hop (no open proxy)."""
    opener = urllib.request.build_opener(_NoRedirect)
    for _hop in range(COVER_MAX_REDIRECTS + 1):
        parsed = urlparse(url)
        if parsed.scheme != "https" or not _allowed_cover_host(parsed.hostname or ""):
            raise InvalidInput("That cover address is not allowed.")
        _assert_public_host(parsed.hostname or "")
        request = urllib.request.Request(
            url, headers={"User-Agent": "aab-catalogue/1.0"})
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.read(COVER_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                url = urllib.parse.urljoin(url, exc.headers["Location"])
                continue
            raise InvalidInput("That cover could not be loaded.") from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise InvalidInput("That cover could not be reached.") from None
    raise InvalidInput("That cover redirects too many times.")


def local_cover(settings: Settings, url: str) -> Path:
    """Cached cover file for an allowlisted provider URL, downloading it once."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    folder = settings.media_dir / "catalogue-covers"
    for existing in folder.glob(f"{digest}.*") if folder.is_dir() else ():
        return existing
    data = _open_cover(url)
    if not data or len(data) > COVER_MAX_BYTES:
        raise InvalidInput("That cover is too large.")
    suffix = _COVER_SUFFIX.get(_sniff_image(data))
    if suffix is None:
        raise InvalidInput("That address did not return an image.")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest}{suffix}"
    temporary = target.with_suffix(f"{suffix}.part")
    temporary.write_bytes(data)
    temporary.replace(target)
    return target


def _sniff_image(data: bytes) -> str | None:
    return aab_catalogue.sniff_image(data)


def search(engine: Engine, query: str, limit: int = 50) -> list[dict]:
    """Search all enabled catalogue connectors; failures are logged-and-skipped."""
    with engine.connect() as conn:
        rows = db.list_connectors(conn)
    disabled = {row["adapter_id"] for row in rows if not row["enabled"]}
    out: list[dict] = []
    for adapter_id in aab_catalogue.ADAPTERS:
        if adapter_id in disabled:
            continue
        try:
            results = aab_catalogue.search(adapter_id, query)
        except AabError:
            continue
        except Exception:  # noqa: BLE001 - one bad source must never fail the search
            log.warning("catalogue source %s failed", adapter_id, exc_info=True)
            continue
        out.extend(_result(result) for result in results[:limit])
    return out[:limit]


def cover_mime(path: Path) -> str:
    return {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
            ".webp": "image/webp"}.get(path.suffix, "application/octet-stream")


def highlights(limit: int = 12) -> dict:
    """Hot / trending / latest public books, degrading to empty rails when offline.

    The three rails are fetched concurrently: each source gets its own short timeout,
    so the home page waits for the slowest one at most, not their sum.
    """
    rails = ("hot", "trending", "latest")
    with ThreadPoolExecutor(max_workers=len(rails)) as pool:
        futures = {rail: pool.submit(aab_catalogue.discover, rail, limit)
                   for rail in rails}
        return {rail: [_result(result) for result in futures[rail].result()]
                for rail in rails}


def import_public(engine: Engine, caller: Caller, *, adapter_id: str,
                  identifier: str, title: str | None = None,
                  author: str | None = None, language: str | None = None,
                  settings: Settings | None = None) -> dict:
    """Queue a public-domain edition for ingest, owned by the importing account.

    The worker downloads the edition and creates the work, so the book slot is checked
    here and the resulting ingest job carries the same requester for quota counting and
    private LLM resolution. The card metadata is carried in the job payload because the
    downloaded edition often lacks a usable title or author.
    """
    if aab_catalogue.get_adapter(adapter_id) is None:
        raise NotFound("catalogue adapter not found")
    if settings is not None:
        ensure_media_bytes(settings)
    identifier = identifier.strip()
    if not identifier:
        raise NotFound("catalogue item not found")
    metadata = {key: value.strip() for key, value in
                (("title", title), ("author", author), ("language", language))
                if value and value.strip()}
    with engine.begin() as conn:
        if caller.user_id:
            db.lock_user(conn, caller.user_id)
            prior = db.find_owned_catalogue_work(
                conn, owner_id=caller.user_id, adapter_id=adapter_id,
                identifier=identifier)
            if prior is not None:
                # "Delete" only hides a work. Re-importing the same catalogue item is
                # an explicit request to bring that copy back, with its audio, cast,
                # bookmarks and progress intact — never a second work and a new quota
                # slot.
                db.add_library_entry(conn, user_id=caller.user_id,
                                     work_id=prior["id"])
                db.record_audit(conn, actor=_actor(caller),
                                action="catalogue.user_import_restored",
                                target_type="work", target_id=prior["id"])
                return {"job_id": db.latest_job_for_work(conn, prior["id"]),
                        "created": False, "restored": True,
                        "work_id": prior["id"]}
            quota_service.require_book_slot(
                conn, caller.user_id, admin=caller.admin,
                pending=db.pending_catalogue_imports(conn, caller.user_id))
        suffix = caller.user_id or "system"
        job_id, created = db.enqueue(
            conn, kind="catalogue.import", target_type="catalogue",
            target_id=f"{adapter_id}:{identifier}", priority=40,
            idempotency_key=f"catalogue:{adapter_id}:{identifier}:{suffix}",
            requested_by=caller.user_id, payload=metadata or None)
        db.record_audit(conn, actor=_actor(caller), action="catalogue.user_import",
                        target_type="catalogue",
                        target_id=f"{adapter_id}:{identifier}")
    return {"job_id": job_id, "created": created,
            "restored": False, "work_id": None}
