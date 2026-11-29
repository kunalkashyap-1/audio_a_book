"""Prometheus text-format metrics: counters, gauges and histograms.

Pure-stdlib — the API and the worker each expose ``/metrics`` and Prometheus
scrapes them. Series families are bounded by route templates (see
``services.api.middleware.route_template``) and by the label values
``aab_db`` emits.

Families emitted by the API:

- ``aab_http_requests_total`` (counter, ``method``/``route``/``status``)
- ``aab_http_request_duration_seconds`` (histogram, ``method``/``route``)
- ``aab_jobs_by_state`` (gauge, ``state``) — from the jobs table
- ``aab_job_events_total`` (counter, ``event``) — cumulative job transitions
- ``aab_works_by_status`` (gauge, ``status``) — from the works table
- ``aab_users_total`` (gauge)
- ``aab_media_bytes`` (gauge)

Emitted by the worker:

- ``aab_worker_ticks_total`` (counter)
- ``aab_worker_loop_errors_total`` (counter)
- ``aab_worker_jobs_handled_total`` (counter, ``kind``)
"""

from __future__ import annotations

import bisect
import threading
from collections import defaultdict
from typing import Iterable

DEFAULT_BUCKETS: tuple[float, ...] = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0,
    120.0, 300.0, 600.0,
)


def _fmt(value: float) -> str:
    if isinstance(value, int):
        return str(value)
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(value)


def _labels(labels: dict | None) -> str:
    return ",".join(f'{key}="{value}"' for key, value in sorted((labels or {}).items()))


def _sample(name: str, labels: tuple[tuple[str, str], ...], value: float) -> str:
    text = _labels(dict(labels))
    return f"{name}{{{text}}} {_fmt(value)}" if text else f"{name} {_fmt(value)}"


class _Series:
    """One metric family; values are keyed by the sorted label tuple."""

    def __init__(self, name: str, help_text: str, kind: str,
                 buckets: tuple[float, ...] = DEFAULT_BUCKETS) -> None:
        self.name = name
        self.help_text = help_text
        self.kind = kind  # "counter" | "gauge" | "histogram"
        self._buckets = tuple(sorted(set(buckets)))
        self._values: dict[tuple[tuple[str, str], ...], float] = defaultdict(float)
        # Histogram per key: [bucket counts, total count, total sum].
        self._hists: dict[tuple[tuple[str, str], ...],
                          tuple[list[int], int, float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(labels: dict | None) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((labels or {}).items()))

    # -- mutation ------------------------------------------------------------

    def inc(self, labels: dict | None, value: float = 1.0) -> None:
        with self._lock:
            self._values[self._key(labels)] += value

    def set(self, labels: dict | None, value: float) -> None:
        with self._lock:
            self._values[self._key(labels)] = float(value)

    def observe(self, labels: dict | None, value: float) -> None:
        key = self._key(labels)
        index = bisect.bisect_left(self._buckets, value)
        with self._lock:
            state = self._hists.get(key)
            if state is None:
                state = [[0] * len(self._buckets), 0, 0.0]
                self._hists[key] = state
            for i in range(index, len(self._buckets)):
                state[0][i] += 1
            state[1] += 1
            state[2] += value

    # -- rendering -----------------------------------------------------------

    def render_lines(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help_text}" if self.help_text
            else f"# HELP {self.name}",
            f"# TYPE {self.name} {self.kind}",
        ]
        with self._lock:
            if self.kind in ("counter", "gauge"):
                lines.extend(_sample(self.name, key, value)
                             for key, value in sorted(self._values.items()))
            else:
                for key in sorted(set(self._values) | set(self._hists)):
                    counts, total, total_sum = self._hists.get(
                        key, ([0] * len(self._buckets), 0, 0.0))
                    for le, count in zip(self._buckets, counts):
                        lines.append(_sample(f"{self.name}_bucket",
                                             key + (("le", f"{le}"),), count))
                    lines.append(_sample(f"{self.name}_bucket", key + (("le", "+Inf"),),
                                         float(total)))
                    lines.append(_sample(f"{self.name}_sum", key, total_sum))
                    lines.append(_sample(f"{self.name}_count", key, total))
        return lines


class Registry:
    """A set of metric families, keyed by name."""

    def __init__(self) -> None:
        self._series: dict[str, _Series] = {}
        self._lock = threading.Lock()

    def _for(self, name: str, kind: str, help_text: str,
             buckets: tuple[float, ...] | None = None) -> _Series:
        with self._lock:
            series = self._series.get(name)
            if series is None:
                series = _Series(name, help_text, kind, buckets or DEFAULT_BUCKETS)
                self._series[name] = series
            return series

    def counter(self, name: str, help_text: str = "") -> _Series:
        return self._for(name, "counter", help_text, None)

    def gauge(self, name: str, help_text: str = "") -> _Series:
        return self._for(name, "gauge", help_text, None)

    def histogram(self, name: str, help_text: str = "",
                  buckets: tuple[float, ...] = DEFAULT_BUCKETS) -> _Series:
        return self._for(name, "histogram", help_text, buckets)

    def render(self) -> str:
        with self._lock:
            series = list(self._series.values())
        lines = [line for s in series for line in s.render_lines()]
        return "\n".join(lines) + ("\n" if lines else "")

    def apply_samples(self, samples: Iterable[dict]) -> None:
        """Set gauge/counter values from ``aab_db.metric_samples`` output."""
        for sample in samples:
            self._for(sample["name"], sample.get("kind", "gauge"),
                      sample.get("help_text", "")).set(sample["labels"], sample["value"])


# The process-wide default registry used by the API and the worker.
registry = Registry()


def counter(name: str, help_text: str = "") -> _Series:
    return registry.counter(name, help_text)


def gauge(name: str, help_text: str = "") -> _Series:
    return registry.gauge(name, help_text)


def histogram(name: str, help_text: str = "",
              buckets: tuple[float, ...] = DEFAULT_BUCKETS) -> _Series:
    return registry.histogram(name, help_text, buckets)


def inc(name: str, labels: dict | None = None, value: float = 1.0,
        help_text: str = "") -> None:
    counter(name, help_text).inc(labels, value)


def set_gauge(name: str, labels: dict | None = None, value: float = 0.0,
              help_text: str = "") -> None:
    gauge(name, help_text).set(labels, value)


def observe(name: str, labels: dict | None = None, value: float = 0.0,
            help_text: str = "") -> None:
    histogram(name, help_text).observe(labels, value)


def render() -> str:
    return registry.render()


def apply_samples(samples: Iterable[dict]) -> None:
    registry.apply_samples(samples)
