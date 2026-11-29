"""Web search for the base character set (SearxNG if configured, else Bing, then DuckDuckGo).

`search(query, settings) -> list[SearchResult]`. Snippets and URLs are passed to the LLM
to build a base cast; failures return [].
"""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

from aab_core import Settings

log = logging.getLogger("aab.llm.websearch")

_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


def results_text(results, limit: int = 5) -> str:
    lines = []
    for r in results[:limit]:
        if r.snippet:
            lines.append(f"- {r.title}\n  {r.url}\n  {r.snippet}")
        else:
            lines.append(f"- {r.title}\n  {r.url}")
    return "\n".join(lines)


def search(query: str, settings: Settings, limit: int | None = None) -> list[SearchResult]:
    """Search the web; [] on failure or when no backend is configured."""
    limit = settings.search_limit if limit is None else limit
    try:
        if settings.search_url:
            results = _search_searxng(settings.search_url, query, limit)
            if results:
                return results
        results = _search_bing(query, limit)
        if results:
            return results
        return _search_duckduckgo(query, limit)
    except Exception as exc:
        log.warning("web search failed for %r: %s", query, exc)
        return []


def _fetch_str(url: str, headers: dict[str, str] | None = None,
               timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read().decode("utf-8", errors="replace")


def _fetch_json(url: str, headers: dict[str, str] | None = None,
                timeout: float = 20.0) -> dict:
    return json.loads(_fetch_str(url, headers, timeout))


def _search_searxng(base_url: str, query: str, limit: int) -> list[SearchResult]:
    url = f"{base_url.rstrip('/')}/search?q={urllib.parse.quote(query)}&format=json&language=en"
    data = _fetch_json(url)
    out = []
    for row in data.get("results", [])[:limit]:
        out.append(SearchResult(title=row.get("title", "").strip(),
                                url=row.get("url", "").strip(),
                                snippet=(row.get("content") or "").strip()))
    return out


def _unwrap_uddg(href: str) -> str:
    """DuckDuckGo l/?uddg= redirect → real URL; relative → absolute."""
    if "//duckduckgo.com/l/" in href:
        value = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg", [None])[0]
        if value:
            return value
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return "https://duckduckgo.com" + href
    return href


def _strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", "", value).strip()


def _decode_bing_dest(href: str) -> str:
    """Decode a Bing result link to the real destination URL.

    Bing links to `/ck/a?!...&u=<base64url destination>` with a random 2-char salt prefix
    on the base64 payload; the real URL lives in the `u` param.
    """
    try:
        href = html.unescape(href)
        query = urllib.parse.urlparse(href).query.lstrip("!")
        encoded = urllib.parse.parse_qs(query, keep_blank_values=True).get("u", [""])[0]
        for offset in range(0, 4):
            candidate = encoded[offset:]
            if not candidate:
                continue
            try:
                decoded = base64.urlsafe_b64decode(
                    candidate + "=" * (-len(candidate) % 4)).decode("utf-8", errors="strict")
            except Exception:
                continue
            if decoded.startswith(("http://", "https://")):
                return decoded
    except Exception:
        pass
    return ""


def _search_bing(query: str, limit: int) -> list[SearchResult]:
    """HTML search via Bing (default when SearxNG is not configured)."""
    url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}&count={limit}"
    body = _fetch_str(url)
    out: list[SearchResult] = []
    for block in re.findall(r'<li class="b_algo[^"]*"(.*?)(?=<li class="b_algo|\Z)', body, re.S):
        header = re.search(r'<h2>(.*?)</h2>', block, re.S)
        if not header:
            continue
        anchor = re.search(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', header.group(1), re.S)
        if not anchor:
            continue
        title = html.unescape(_strip_tags(anchor.group(2))).strip()
        dest = _decode_bing_dest(anchor.group(1))
        if not title or not dest:
            continue
        snippet = ""
        for pattern in (r'class="b_lineclamp2"[^>]*>(.*?)</p>',
                        r'class="b_caption"[^>]*>(.*?)</div>',
                        r'class="b_snippet[^"]*"[^>]*>(.*?)</p>'):
            snippet_match = re.search(pattern, block, re.S)
            if snippet_match:
                snippet = html.unescape(_strip_tags(snippet_match.group(1))).strip()
                break
        out.append(SearchResult(title=title, url=dest, snippet=snippet))
        if len(out) >= limit:
            break
    return out


def _search_duckduckgo(query: str, limit: int) -> list[SearchResult]:
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
    body = _fetch_str(url)
    # Modern DDG html: each organic result is a <div class="result…"> block holding a
    # `result__a` link and a `result__snippet`. Ad blocks carry "result--ad".
    containers = re.findall(
        r'<div class="result[^"]*".*?(?=<div class="result[^"]*"|\Z)', body, re.S)

    out: list[SearchResult] = []
    for container in containers:
        if "result--ad" in container or 'class="result__a"' not in container:
            continue
        link = re.search(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                         container, re.S)
        if not link:
            link = re.search(r'<a[^>]*href="([^"]+)"[^>]*class="result__a"[^>]*>(.*?)</a>',
                             container, re.S)
        if not link:
            continue
        url_out = _unwrap_uddg(link.group(1))
        if not url_out or "duckduckgo.com" in url_out.lower():
            continue
        snippet_match = re.search(r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>',
                                  container, re.S)
        snippet = html.unescape(_strip_tags(snippet_match.group(1))) if snippet_match else ""
        out.append(SearchResult(
            title=html.unescape(_strip_tags(link.group(2))).strip(),
            url=url_out,
            snippet=snippet.strip(),
        ))
        if len(out) >= limit:
            break
    return out
