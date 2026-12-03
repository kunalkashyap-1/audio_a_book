"""Prometheus exposition endpoint for the worker process (port 9100 by default).

Same metrics as the API: job counters/gauges from the shared DB plus worker-loop
counters (ticks, loop errors, jobs handled). Scraped by Prometheus through the
``aab-worker`` target in the monitoring profile.
"""

from __future__ import annotations

import hmac
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import aab_metrics
from aab_core import Settings
from aab_db import make_engine, metric_samples

log = logging.getLogger("aab.worker.metrics")


def start_metrics_server(settings: Settings, port: int | None = None):
    """Start the /metrics HTTP server in a daemon thread. Returns the server."""
    port = settings.worker_metrics_port if port is None else port
    if port is None or port < 0:
        return None
    engine = make_engine(settings.database_url)

    class Handler(BaseHTTPRequestHandler):
        def _authorized(self) -> bool:
            token = settings.metrics_token
            if not token:
                return True
            header = self.headers.get("authorization", "")
            supplied = header[7:] if header.lower().startswith("bearer ") else ""
            if not supplied:
                supplied = self.headers.get("x-admin-token", "")
            if not supplied:
                query = parse_qs(urlsplit(self.path).query)
                supplied = (query.get("token") or [""])[0]
            return bool(supplied) and hmac.compare_digest(token, supplied)

        def do_GET(self):
            if self.path.split("?", 1)[0] != "/metrics":
                self.send_response(404)
                self.end_headers()
                return
            if not self._authorized():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Bearer realm="metrics"')
                self.end_headers()
                return
            aab_metrics.apply_samples(metric_samples(settings, engine))
            body = aab_metrics.render().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # scraper disconnected; nothing to recover

        def log_message(self, fmt, *args):
            log.debug("metrics-request: %s", fmt % args)

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="aab.worker.metrics",
                              daemon=True)
    thread.start()
    log.info("metrics.listening", extra={"port": port})
    return server
