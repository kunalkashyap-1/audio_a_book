"""HTTP middleware: Prometheus metrics, security headers, rate limiting.

Stack (outermost first): ``http_metrics`` → ``security_headers`` → ``rate_limit``.
Starlette's ``add_middleware`` inserts at the front, so ``install_middlewares``
registers in reverse order to get that nesting.

Metrics are pure-stdlib (``aab_metrics``); the worker uses the same families.
"""

from __future__ import annotations

import math
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

import aab_metrics
from aab_core import AabError, Settings, reset_request_context, set_request_context
from services.api.dependencies import Caller, get_caller

# ---------------------------------------------------------------- metrics


def route_template(request: Request) -> str:
    """The Prometheus ``route`` label: the matched FastAPI template or a
    normalised path (user input never leaks into the metric labels)."""
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    if template:
        return template
    path = request.url.path
    return "/".join(":id" if _ID_SEGMENT_RE.fullmatch(segment) else segment
                    for segment in path.split("/"))


_ID_SEGMENT_RE = re.compile(r"[a-z]{2,3}_\w{6,}")


def request_ip(request: Request) -> str | None:
    """Best-effort client address for audit records.

    Proxy headers are honoured because the API is expected to sit behind a tunnel or
    Vercel rewrite. They are caller-controlled, so this is for the audit trail only -
    authorization and rate limiting must not trust it.
    """
    forwarded = (request.headers.get("cf-connecting-ip")
                 or request.headers.get("x-forwarded-for"))
    if forwarded:
        return forwarded.split(",")[0].strip()[:45] or None
    return request.client.host if request.client else None


async def http_metrics(request: Request, call_next: Callable) -> Response:
    """Count and time every API request; self-scrape endpoints are excluded."""
    if request.url.path.endswith("/metrics"):
        return await call_next(request)
    # Correlate client reports, proxy access logs and server logs. An upstream-supplied id
    # (Caddy, a load balancer) is preserved; otherwise generate one.
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    request.state.request_id = request_id
    # Any request counts as activity for the API's idle TTS release.
    request.app.state.last_activity = time.monotonic()
    # Jobs enqueued while serving this request inherit who asked and from where, so the
    # admin job view can show an accountable trail without every service passing it on.
    context_token = set_request_context(
        ip=request_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:300] or None)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        aab_metrics.inc("aab_http_requests_total",
                        {"method": request.method, "route": route_template(request),
                         "status": "500"},
                        help_text="HTTP requests served by the API")
        raise
    finally:
        reset_request_context(context_token)
    response.headers.setdefault("X-Request-ID", request_id)
    elapsed = time.perf_counter() - started
    route = route_template(request)
    aab_metrics.observe("aab_http_request_duration_seconds",
                        {"method": request.method, "route": route}, elapsed,
                        help_text="HTTP request duration in seconds")
    aab_metrics.inc("aab_http_requests_total",
                    {"method": request.method, "route": route,
                     "status": str(response.status_code)},
                    help_text="HTTP requests served by the API")
    return response


# ---------------------------------------------------------------- security headers

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Permitted-Cross-Domain-Policies": "none",
    "X-DNS-Prefetch-Control": "off",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


async def security_headers(request: Request, call_next: Callable) -> Response:
    response = await call_next(request)
    settings: Settings = request.app.state.settings
    for name, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if settings.public_base_url.startswith("https"):
        response.headers.setdefault("Strict-Transport-Security",
                                    "max-age=31536000; includeSubDomains")
    return response


# ---------------------------------------------------------------- rate limiting

class SlidingWindowLimiter:
    """Per-key sliding-window budget.

    ``check`` records the hit and returns ``0.0`` when admitted, or the seconds
    until the window frees when the budget is exhausted.
    """

    def __init__(self, capacity: int, window_s: float) -> None:
        self.capacity = capacity
        self.window_s = window_s
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> float:
        if self.capacity <= 0:
            return 0.0
        now = time.monotonic()
        with self._lock:
            events = self._events[key]
            while events and events[0] <= now - self.window_s:
                events.popleft()
            if len(events) >= self.capacity:
                return max(0.01, events[0] + self.window_s - now)
            events.append(now)
            return 0.0

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


# (method or None, path pattern, rule name). First match wins; GET polls on chapter
# audio are reads and fall through to the default rule.
_RULES: tuple[tuple[str | None, re.Pattern[str], str], ...] = (
    ("POST", re.compile(r"^/api/(?:v1/)?books/[^/]+/generate$"), "generate"),
    ("POST", re.compile(r"^/api/(?:v1/)?chapters/[^/]+/audio$"), "generate"),
    (None, re.compile(r"^/api/(?:v1/)?auth/(?:login|register|refresh)$"), "auth"),
    ("POST", re.compile(r"^/api/(?:v1/)?books$"), "upload"),
    ("GET", re.compile(r"^/api/(?:v1/)?books$"), "search"),
)

# Rule name → ``Settings`` field holding ``(capacity, window_s)``.
_RULE_FIELDS = {
    "default": "rate_limit_default",
    "search": "rate_limit_search",
    "upload": "rate_limit_upload",
    "generate": "rate_limit_generate",
    "auth": "rate_limit_auth",
}


def _rule_for(method: str, path: str) -> str | None:
    """Rule name for a request, or ``None`` when limiting does not apply."""
    if path.endswith("/metrics"):
        return None
    for rule_method, pattern, name in _RULES:
        if (rule_method is None or rule_method == method) and pattern.fullmatch(path):
            return name
    return "default"


def _client_ip(request: Request) -> str:
    client = request.client
    return client.host if client else "unknown"


async def rate_limit(request: Request, call_next: Callable) -> Response:
    """Reject requests that exhaust their sliding-window budget with a 429."""
    rule_name = _rule_for(request.method, request.url.path)
    if rule_name is None:
        return await call_next(request)
    limiter = request.app.state.rate_limiters[rule_name]
    if limiter.capacity <= 0:
        return await call_next(request)
    try:
        caller = get_caller(request)
    except AabError:
        # An invalid credential: the route will reject it (401/403); count by IP here.
        caller = Caller()
    key = f"u:{caller.user_id}" if caller.authenticated else f"ip:{_client_ip(request)}"
    retry_after = limiter.check(key)
    if retry_after <= 0:
        return await call_next(request)
    body = {
        "code": "too_many_requests",
        "message": "Too many requests. Wait a moment and try again.",
        "retry_after": round(retry_after, 2),
    }
    return JSONResponse(status_code=429, content=body,
                        headers={"Retry-After": str(math.ceil(retry_after))})


def install_middlewares(app: FastAPI) -> None:
    """Register the middleware stack; called at the end of ``create_app``."""
    app.state.rate_limiters = {
        name: SlidingWindowLimiter(*getattr(app.state.settings, f"rate_limit_{name}"))
        for name in _RULE_FIELDS
    }
    app.middleware("http")(rate_limit)
    app.middleware("http")(security_headers)
    app.middleware("http")(http_metrics)
