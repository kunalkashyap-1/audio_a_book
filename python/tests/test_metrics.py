"""Metrics module tests: exposition format, DB samples, worker server."""

from __future__ import annotations

import urllib.request

import aab_db as db
from aab_metrics import Registry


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
