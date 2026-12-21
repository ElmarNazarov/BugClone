# SPDX-License-Identifier: Apache-2.0
"""Worker metrics with the names of docs/operator-guide.md (GAP-03 / DEC-013, NFR-16).

Metrics are recorded in a per-process ``prometheus_client`` registry (exposed with
``worker --metrics-port``) and mirrored to the OpenTelemetry metrics API when it is importable; the
API is a no-op until an SDK ``MeterProvider`` is configured (OTLP to the collector in the
observability overlay). Case, run and project ids are never labels.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest, start_http_server

try:  # optional mirror; the API package is a no-op without an SDK provider
    from opentelemetry import metrics as _otel_metrics
except ImportError:  # pragma: no cover - depends on the environment
    _otel_metrics = None  # type: ignore[assignment]

_DURATION_BUCKETS = (5, 15, 30, 60, 120, 300, 600, 900, 1200, 1800, 3600)
_SIZE_BUCKETS = (256, 1024, 4096, 16384, 65536, 262144, 1048576, 4194304, 16777216)
_ROW_BUCKETS = (1, 2, 5, 10, 25, 50, 100, 250, 1000, 10000, 100000, 1000000)


class WorkerMetrics:
    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry(auto_describe=True)
        r = self.registry
        self.runs = Counter("bugclone_runs", "Finished runs by outcome and profile", ["outcome", "profile"], registry=r)
        self.run_duration = Histogram(
            "bugclone_run_duration_seconds", "Run wall-clock duration", buckets=_DURATION_BUCKETS, registry=r
        )
        self.oracle_runs = Counter("bugclone_oracle_runs", "Oracle evaluations by outcome", ["outcome"], registry=r)
        self.candidate_accept_ratio = Gauge(
            "bugclone_candidate_accept_ratio", "Accepted / evaluated candidates of the last reduction", registry=r
        )
        self.candidate_size = Histogram(
            "bugclone_candidate_size_bytes", "Canonical size of evaluated candidates", buckets=_SIZE_BUCKETS, registry=r
        )
        self.rows_before = Histogram(
            "bugclone_fixture_rows_before", "Rows of the fixture before reduction", buckets=_ROW_BUCKETS, registry=r
        )
        self.rows_after = Histogram(
            "bugclone_fixture_rows_after", "Rows of the minimal fixture", buckets=_ROW_BUCKETS, registry=r
        )
        self.queue_depth = Gauge("bugclone_queue_depth", "Queued and retrying runs", registry=r)
        self.active_sandboxes = Gauge("bugclone_active_sandboxes", "Sandboxes held by this worker", registry=r)
        self.cleanup_failures = Counter("bugclone_cleanup_failures", "Sandbox cleanups that failed", registry=r)
        self.sandbox_denials = Counter(
            "bugclone_sandbox_denials", "Launch manifests denied by the sandbox policy", ["rule"], registry=r
        )
        self.model_tokens = Counter("bugclone_model_tokens", "Model tokens by direction", ["direction"], registry=r)
        self.heartbeat_age = Gauge(
            "bugclone_worker_heartbeat_age_seconds",
            "Seconds since the worker's last heartbeat",
            ["worker_id"],
            registry=r,
        )
        self._otel: dict[str, Any] = {}
        if _otel_metrics is not None:
            meter = _otel_metrics.get_meter("bugclone_orchestrator")
            self._otel = {
                "runs": meter.create_counter("bugclone_runs_total"),
                "run_duration": meter.create_histogram("bugclone_run_duration_seconds", unit="s"),
                "oracle_runs": meter.create_counter("bugclone_oracle_runs_total"),
                "cleanup_failures": meter.create_counter("bugclone_cleanup_failures_total"),
                "sandbox_denials": meter.create_counter("bugclone_sandbox_denials_total"),
                "model_tokens": meter.create_counter("bugclone_model_tokens_total"),
                "queue_depth": meter.create_gauge("bugclone_queue_depth"),
                "active_sandboxes": meter.create_gauge("bugclone_active_sandboxes"),
                "heartbeat_age": meter.create_gauge("bugclone_worker_heartbeat_age_seconds", unit="s"),
            }

    # ------------------------------------------------------------------ recorders
    def run_finished(self, *, outcome: str, profile: str, duration_s: float | None) -> None:
        self.runs.labels(outcome, profile).inc()
        self._mirror("runs", 1, {"outcome": outcome, "profile": profile})
        if duration_s is not None and duration_s >= 0:
            self.run_duration.observe(duration_s)
            self._mirror("run_duration", duration_s)

    def oracle_run(self, outcome: str) -> None:
        self.oracle_runs.labels(outcome).inc()
        self._mirror("oracle_runs", 1, {"outcome": outcome})

    def candidate(self, size_bytes: int) -> None:
        self.candidate_size.observe(max(0, size_bytes))

    def reduction(self, *, rows_before: int, rows_after: int, accepted: int, evaluated: int) -> None:
        self.rows_before.observe(rows_before)
        self.rows_after.observe(rows_after)
        if evaluated > 0:
            self.candidate_accept_ratio.set(accepted / evaluated)

    def cleanup_failed(self) -> None:
        self.cleanup_failures.inc()
        self._mirror("cleanup_failures", 1)

    def sandbox_denied(self, rule: str) -> None:
        self.sandbox_denials.labels(rule).inc()
        self._mirror("sandbox_denials", 1, {"rule": rule})

    def tokens(self, direction: str, amount: int) -> None:
        if amount > 0:
            self.model_tokens.labels(direction).inc(amount)
            self._mirror("model_tokens", amount, {"direction": direction})

    def set_queue_depth(self, depth: int) -> None:
        self.queue_depth.set(depth)
        self._mirror("queue_depth", depth)

    def set_active_sandboxes(self, count: int) -> None:
        self.active_sandboxes.set(count)
        self._mirror("active_sandboxes", count)

    def set_heartbeat_age(self, worker_id: str, age_s: float) -> None:
        self.heartbeat_age.labels(worker_id).set(age_s)
        self._mirror("heartbeat_age", age_s, {"worker_id": worker_id})

    # ------------------------------------------------------------------ exposition
    def render(self) -> bytes:
        return generate_latest(self.registry)

    def serve(self, port: int, host: str = "127.0.0.1") -> None:
        """Expose ``/metrics`` on ``host:port`` (loopback by default; scrape through the collector)."""
        start_http_server(port, addr=host, registry=self.registry)

    def _mirror(self, name: str, value: float, attributes: dict[str, str] | None = None) -> None:
        instrument = self._otel.get(name)
        if instrument is None:
            return
        if hasattr(instrument, "add"):
            instrument.add(value, attributes or {})
        elif hasattr(instrument, "record"):
            instrument.record(value, attributes or {})
        elif hasattr(instrument, "set"):
            instrument.set(value, attributes or {})
