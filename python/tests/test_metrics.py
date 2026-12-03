"""Metrics module tests: exposition format, DB samples, worker server, scrape auth."""

from __future__ import annotations

import dataclasses
import urllib.error
import urllib.request

from fastapi.testclient import TestClient

import aab_db as db
from aab_metrics import Registry
from services.api.app import create_app


def test_counter_render() -> None:
    reg = Registry()
    counter = reg.counter("aab_test_requests_total", "test counter")
    counter.inc({"status": "200"})
    counter.inc({"status": "200"})
    counter.inc({"status": "500"}, 2)
    text = reg.render()
    assert "# HELP aab_test_requests_total test counter" in text
    assert "# TYPE aab_test_requests_total counter" in text
    assert 'aab_test_requests_total{status="200"} 2' in text
    assert 'aab_test_requests_total{status="500"} 2' in text


def test_gauge_set() -> None:
    reg = Registry()
    reg.gauge("aab_test_gauge", "test gauge").set({"state": "queued"}, 3)
    assert 'aab_test_gauge{state="queued"} 3' in reg.render()
    assert "# TYPE aab_test_gauge gauge" in reg.render()


def test_histogram_render() -> None:
    reg = Registry()
    hist = reg.histogram("aab_test_duration", "duration", buckets=(1.0, 2.0))
    hist.observe({}, 0.5)
    hist.observe({}, 1.5)
    hist.observe({}, 3.0)
    text = reg.render()
    assert "# TYPE aab_test_duration histogram" in text
    assert 'aab_test_duration_bucket{le="1.0"} 1' in text
    assert 'aab_test_duration_bucket{le="2.0"} 2' in text
    assert 'aab_test_duration_bucket{le="+Inf"} 3' in text
    assert "aab_test_duration_count 3" in text
    assert "aab_test_duration_sum" in text
    assert reg.render().endswith("\n")


def test_empty_registry_renders_nothing() -> None:
    assert Registry().render() == ""


def test_metric_samples_reflect_db(engine, settings, sample_path) -> None:
    from services.api.services import books as books_service

    books_service.create_upload(
        settings, engine, filename="metrics-book.txt",
        content=sample_path.read_bytes(), title="Metrics Book", author="A",
        language="en", rights_basis="public_domain_us")
    with engine.connect() as conn:
        db.enqueue(conn, kind="tts.chapter", target_type="chapter", target_id="ch_x",
                   idempotency_key="tts:test1")

    samples = {s["name"]: s for s in db.metric_samples(settings, engine)}
    assert samples["aab_works_by_status"] == {
        "name": "aab_works_by_status", "labels": {"status": "new"},
        "value": 1, "kind": "gauge"}
    assert samples["aab_job_events_total"] == {
        "name": "aab_job_events_total", "labels": {"event": "queued"},
        "value": 1, "kind": "counter"}
    assert samples["aab_media_bytes"]["value"] > 0
    assert samples["aab_users_total"]["value"] == 0


def test_worker_metrics_server_serves_prometheus_text(engine, settings) -> None:
    from services.worker.worker.metrics_server import start_metrics_server

    server = start_metrics_server(settings, port=0)
    try:
        assert server is not None
        port = server.server_address[1]
        body = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/metrics").read().decode()
        assert "aab_media_bytes" in body
        assert "aab_users_total" in body
    finally:
        server.shutdown()
        server.server_close()


def test_api_metrics_require_admin_when_accounts_are_enabled(settings) -> None:
    secured = dataclasses.replace(settings, admin_token="secret")
    client = TestClient(create_app(secured))
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/api/v1/metrics",
                      headers={"x-admin-token": "wrong"}).status_code == 401
    assert client.get("/api/v1/metrics",
                      headers={"x-admin-token": "secret"}).status_code == 200


def test_api_metrics_use_scoped_scrape_token(settings) -> None:
    secured = dataclasses.replace(settings, admin_token="secret",
                                  metrics_token="scrape-token")
    client = TestClient(create_app(secured))
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/api/v1/metrics",
                      headers={"authorization": "Bearer wrong"}).status_code == 401
    response = client.get("/api/v1/metrics",
                          headers={"authorization": "Bearer scrape-token"})
    assert response.status_code == 200
    assert "aab_media_bytes" in response.text
    # The operator token is not the scrape credential.
    assert client.get("/api/v1/metrics",
                      headers={"x-admin-token": "secret"}).status_code == 401


def test_open_instance_metrics_stay_available(settings) -> None:
    client = TestClient(create_app(settings))
    response = client.get("/api/v1/metrics")
    assert response.status_code == 200
    assert "aab_media_bytes" in response.text


def test_worker_metrics_server_requires_scrape_token(engine, settings) -> None:
    from services.worker.worker.metrics_server import start_metrics_server

    secured = dataclasses.replace(settings, metrics_token="scrape-token")
    server = start_metrics_server(secured, port=0)
    try:
        assert server is not None
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/metrics"
        try:
            urllib.request.urlopen(url)
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("unauthenticated scrape should be rejected")
        request = urllib.request.Request(
            url, headers={"Authorization": "Bearer scrape-token"})
        body = urllib.request.urlopen(request).read().decode()
        assert "aab_media_bytes" in body
    finally:
        server.shutdown()
        server.server_close()
