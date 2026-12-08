"""Same-origin cover proxy: allowlisting, caching and the auth status probe."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from aab_core import InvalidInput
from services.api.app import create_app
from services.api.services import catalogue as catalogue_service

SECRET = "test-jwt-secret-at-least-32-bytes-long!!"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes"


@pytest.fixture()
def auth_settings(settings):
    return dataclasses.replace(settings, jwt_secret=SECRET)


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def test_only_known_provider_hosts_are_allowed() -> None:
    assert catalogue_service._allowed_cover_host("covers.openlibrary.org")
    assert catalogue_service._allowed_cover_host("ia800505.us.archive.org")
    assert catalogue_service._allowed_cover_host("www.gutenberg.org")
    assert not catalogue_service._allowed_cover_host("example.com")
    assert not catalogue_service._allowed_cover_host("localhost")
    assert not catalogue_service._allowed_cover_host("openlibrary.org.evil.test")


def test_cover_fetch_rejects_non_provider_urls() -> None:
    with pytest.raises(InvalidInput):
        catalogue_service._open_cover("https://example.com/a.jpg")
    with pytest.raises(InvalidInput):
        catalogue_service._open_cover("http://covers.openlibrary.org/a.jpg")
    with pytest.raises(InvalidInput):
        catalogue_service._open_cover("https://localhost/a.jpg")


def test_cover_is_downloaded_once_then_cached(settings, monkeypatch) -> None:
    calls = []

    def fake_open(url, timeout=10.0):
        calls.append(url)
        return PNG

    monkeypatch.setattr(catalogue_service, "_open_cover", fake_open)
    url = "https://covers.openlibrary.org/b/id/42-M.jpg"
    first = catalogue_service.local_cover(settings, url)
    second = catalogue_service.local_cover(settings, url)
    assert first == second
    assert first.read_bytes() == PNG
    assert first.suffix == ".png"
    assert calls == [url]


def test_cover_route_serves_the_cached_image(settings, monkeypatch) -> None:
    monkeypatch.setattr(catalogue_service, "_open_cover",
                        lambda url, timeout=10.0: PNG)
    client = make_client(settings)
    url = "https://covers.openlibrary.org/b/id/7-M.jpg"
    response = client.get("/api/v1/catalogue/cover", params={"url": url})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    assert "max-age" in response.headers.get("cache-control", "")


def test_search_results_use_the_cover_proxy(monkeypatch) -> None:
    import aab_catalogue
    from aab_catalogue import SearchResult

    class Fake:
        id = "fake"
        name = "Fake"
        discover_hot = staticmethod(lambda limit=12, timeout=8.0: [
            SearchResult(source="fake", identifier="1", title="T", author=None,
                         language="en", rights_basis="public_domain_us",
                         cover_url="https://covers.openlibrary.org/b/id/9-M.jpg")])

    monkeypatch.setattr(aab_catalogue, "ADAPTERS", {"fake": Fake()})
    rail = catalogue_service.highlights(3)["hot"][0]
    assert rail["cover_url"].startswith("/api/v1/catalogue/cover?url=")
    assert "covers.openlibrary.org" in rail["cover_url"]


def test_auth_status_reports_accounts_and_session(auth_settings) -> None:
    client = make_client(auth_settings)
    anonymous = client.get("/api/v1/auth/status").json()
    assert anonymous == {"accounts_enabled": True, "signed_in": False}

    registered = client.post("/api/v1/auth/register",
                             json={"email": "reader@example.com",
                                   "password": "password1234"})
    assert registered.status_code == 201, registered.text
    signed_in = client.get("/api/v1/auth/status").json()
    assert signed_in == {"accounts_enabled": True, "signed_in": True}

    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/auth/status").json()["signed_in"] is False


def test_auth_status_with_accounts_disabled(settings) -> None:
    client = make_client(dataclasses.replace(settings, jwt_secret=None))
    assert client.get("/api/v1/auth/status").json() == {
        "accounts_enabled": False, "signed_in": False}
