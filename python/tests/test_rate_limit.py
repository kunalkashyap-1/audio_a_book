"""Rate limiting: limits fire with 429 + Retry-After, per rule, and can be disabled."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from fastapi.testclient import TestClient

from services.api.app import create_app
from services.api.middleware import _rule_for

SAMPLE = Path(__file__).parent / "fixtures" / "sample.txt"


def make_client(settings) -> TestClient:
    return TestClient(create_app(settings))


def test_upload_rate_limit_returns_429(settings) -> None:
    tight = dataclasses.replace(settings, rate_limit_upload=(2, 60))
    client = make_client(tight)
    statuses = [
        client.post("/api/v1/books",
                    files={"file": (f"book-{i}.txt", SAMPLE.read_bytes())}).status_code
        for i in range(3)
    ]
    assert statuses[:2] == [201, 201]
    assert statuses[2] == 429


def test_429_envelope_and_retry_after(settings) -> None:
    tight = dataclasses.replace(settings, rate_limit_upload=(1, 60))
    client = make_client(tight)
    assert client.post("/api/v1/books",
                       files={"file": ("a.txt", SAMPLE.read_bytes())}).status_code == 201
    response = client.post("/api/v1/books", files={"file": ("b.txt", SAMPLE.read_bytes())})
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "too_many_requests"
    assert "retry_after" in body
    assert int(response.headers["Retry-After"]) >= 1


def test_search_rate_limit(settings) -> None:
    tight = dataclasses.replace(settings, rate_limit_search=(2, 60))
    client = make_client(tight)
    assert client.get("/api/v1/books").status_code == 200
    assert client.get("/api/v1/books").status_code == 200
    assert client.get("/api/v1/books").status_code == 429


def test_rate_limit_disabled_when_zero(settings) -> None:
    loose = dataclasses.replace(settings, rate_limit_upload=(0, 60))
    client = make_client(loose)
    for i in range(5):
        assert client.post("/api/v1/books",
                           files={"file": (f"b-{i}.txt", SAMPLE.read_bytes())}).status_code == 201


def test_rule_for_paths() -> None:
    assert _rule_for("POST", "/api/v1/books") == "upload"
    assert _rule_for("GET", "/api/v1/books") == "search"
    assert _rule_for("POST", "/api/v1/books/bk_01JB8Z0C4Q7M2X9K/generate") == "generate"
    assert _rule_for("POST", "/api/v1/chapters/ch_01JB8Z0C4Q7M2X9K/audio") == "generate"
    assert _rule_for("POST", "/api/v1/auth/login") == "auth"
    assert _rule_for("POST", "/api/v1/auth/refresh") == "auth"
    assert _rule_for("GET", "/api/v1/chapters/ch_01JB8Z0C4Q7M2X9K/audio") == "default"
    assert _rule_for("GET", "/api/v1/metrics") is None
    assert _rule_for("GET", "/api/v1/health") == "default"
    assert _rule_for("GET", "/media/books/bk_01JB8Z0C4Q7M2X9K/master.m4a") == "default"
