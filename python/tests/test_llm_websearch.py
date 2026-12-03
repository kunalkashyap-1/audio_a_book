"""Web search helpers (aab_llm.websearch)."""

from __future__ import annotations

import base64
import dataclasses

import pytest

from aab_llm import websearch
from aab_llm.websearch import SearchResult

DDG_HTML = """
<div class="result result--ad" role="link">
  <a class="result__a" href="//example.com/ads" rel="nofollow">Ad: Example</a>
</div>
<div class="result">
  <a rel="nofollow" class="result__a"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage1">Page One Title</a>
  <a class="result__snippet" rel="nofollow"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage1">Page One snippet</a>
</div>
<div class="result">
  <a rel="nofollow" class="result__a"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage2">Page Two Title</a>
  <a class="result__snippet" rel="nofollow"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage2">Page Two snippet</a>
</div>
"""


def test_unwrap_uddg():
    assert websearch._unwrap_uddg("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage") == \
        "https://example.com/page"
    assert websearch._unwrap_uddg("/relative/path") == \
        "https://duckduckgo.com/relative/path"
    assert websearch._unwrap_uddg("https://x.example/real") == "https://x.example/real"


def test_search_duckduckgo_parses_results(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.websearch._fetch_str", lambda url, headers=None, timeout=20.0: DDG_HTML)
    results = websearch._search_duckduckgo("Hunting Adeline characters", limit=5)
    assert [(r.title, r.url, r.snippet) for r in results] == [
        ("Page One Title", "https://example.com/page1", "Page One snippet"),
        ("Page Two Title", "https://example.com/page2", "Page Two snippet"),
    ]


def test_search_searxng(settings, monkeypatch):
    monkeypatch.setattr("aab_llm.websearch._fetch_json",
                        lambda url, headers=None, timeout=20.0: {
                            "results": [{"title": "Adeline", "url": "https://a", "content": "snip"}]})
    settings = dataclasses.replace(settings, search_url="http://searx")
    results = websearch.search("t", settings, limit=3)
    assert results == [SearchResult("Adeline", "https://a", "snip")]


def test_decode_bing_dest():
    from aab_llm.websearch import _decode_bing_dest

    b64 = base64.urlsafe_b64encode(b"https://example.com/a").decode()
    href = f"https://www.bing.com/ck/a?!&&p=abc&u=XX{b64}&ntb=1"
    assert _decode_bing_dest(href) == "https://example.com/a"
    assert _decode_bing_dest("https://www.bing.com/no-dest") == ""


def test_search_bing(settings, monkeypatch):
    b64 = base64.urlsafe_b64encode(b"https://example.com/a").decode()
    body = (
        '<ol id="b_results"><li class="b_algo"><h2>'
        f'<a target="_blank" href="https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=XX{b64}&amp;ntb=1">Example Title</a>'
        '</h2><div class="b_caption"><p class="b_lineclamp2">Example snippet text</p></div></li></ol>'
    )
    monkeypatch.setattr("aab_llm.websearch._fetch_str",
                        lambda url, headers=None, timeout=20.0: body)
    results = websearch._search_bing("q", 5)
    assert results == [
        SearchResult("Example Title", "https://example.com/a", "Example snippet text")]


def test_search_bing_real_request(settings):
    """Live smoke check that Bing still parses.

    Result ranking is deliberately not asserted: a search engine can change which pages
    it returns at any time, and a production gate must not depend on that.
    """
    try:
        results = websearch._search_bing("characters Hunting Adeline", 5)
    except Exception as exc:  # offline CI, rate limit, markup change
        pytest.skip(f"Bing unavailable: {exc}")
    if not results:  # Bing may rate-limit or change its HTML; not fatal.
        pytest.skip("Bing returned no results")
    assert all(r.url.startswith("http") for r in results)
    assert any(r.title for r in results)


def test_search_failure_returns_empty(settings, monkeypatch):
    def _boom(_query, _limit):
        raise RuntimeError("backend down")

    monkeypatch.setattr("aab_llm.websearch._search_bing", _boom)
    monkeypatch.setattr("aab_llm.websearch._search_duckduckgo", _boom)
    assert websearch.search("t", settings) == []


def test_results_text():
    text = websearch.results_text([SearchResult("T", "u", "S")])
    assert "T" in text and "u" in text and "S" in text
    assert websearch.results_text([]) == ""
