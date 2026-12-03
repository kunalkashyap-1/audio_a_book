"""Security headers middleware: present on every response; HSTS only for https."""

from __future__ import annotations

import dataclasses

from fastapi.testclient import TestClient

from services.api.app import create_app


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def test_security_headers_present(settings) -> None:
    client = make_client(settings)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Permitted-Cross-Domain-Policies"] == "none"
    assert response.headers["X-DNS-Prefetch-Control"] == "off"
    assert response.headers["Cache-Control"] == "no-store"


def test_security_headers_present_on_media_404(settings) -> None:
    client = make_client(settings)
    response = client.get("/media/books/bk_missing/master.m4a")
    assert response.status_code == 404
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_request_id_is_generated_or_preserved(settings) -> None:
    client = make_client(settings)
    generated = client.get("/api/v1/health")
    assert generated.headers["X-Request-ID"]
    supplied = client.get("/api/v1/health", headers={"x-request-id": "edge-abc-123"})
    assert supplied.headers["X-Request-ID"] == "edge-abc-123"


def test_hsts_only_for_https_base_url(settings) -> None:
    plain = make_client(settings).get("/api/v1/health")
    assert "strict-transport-security" not in plain.headers
    secure = make_client(
        dataclasses.replace(settings, public_base_url="https://example.com")
    ).get("/api/v1/health")
    assert "strict-transport-security" in secure.headers
