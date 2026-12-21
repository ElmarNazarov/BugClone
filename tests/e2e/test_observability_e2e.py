# SPDX-License-Identifier: Apache-2.0
"""The observability overlay live (FR-44, FP-27): the local stack plus OpenTelemetry Collector,
Prometheus and Grafana (pinned images), started with ``scripts/dev/stack.py`` like ``just up
--observability``.

Checked on the running overlay: every Prometheus target is up, the rules are loaded, Grafana's
provisioned datasource is healthy and both dashboards exist, the collector accepts OTLP spans and
metrics and deletes sensitive attributes before Prometheus sees them, and Prometheus scrapes the
API's ``/metrics`` with the dedicated scrape token (INTERFACES 8; skipped with the reason while the
API image does not accept that token). The stack is torn down without leftovers.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.docker, pytest.mark.e2e, pytest.mark.slow]

UP_TIMEOUT_S = 420
SCRAPE_WAIT_S = 120
RECORD_DIR_ENV = "BUGCLONE_E2E_RECORD_DIR"
STATIC_TARGETS = ("bugclone", "bugclone-worker", "otel-collector", "prometheus")
DASHBOARDS = {"bugclone-overview", "bugclone-operations"}
DATASOURCE_UID = "bugclone-prometheus"
API_SCRAPE_SKIP = (
    "the API in this stack does not accept the metrics scrape token (BUGCLONE_METRICS_TOKEN) for GET /metrics "
    "yet (wave4/api, INTERFACES 8); Prometheus' bugclone-api target is wired and reports {status}"
)


@dataclass
class ObservabilityStack:
    stack: Any
    stack_mod: ModuleType
    project: str
    api_url: str
    prometheus_url: str
    grafana_url: str
    grafana_auth: str
    metrics_token_file: Path
    record: dict[str, Any] = field(default_factory=dict)

    def compose(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self.stack.compose(*args),
            cwd=REPO_ROOT,
            env=self.stack.env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )


def _get(url: str, *, headers: dict[str, str] | None = None, timeout: float = 15) -> tuple[int, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(4 << 20).decode("utf-8")
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        body, status = exc.read(1 << 16).decode("utf-8", "replace"), int(exc.code)
    except (urllib.error.URLError, OSError):
        return 0, None
    try:
        return status, json.loads(body)
    except ValueError:
        return status, body


def _wait_for(check: Callable[[], Any], timeout_s: float, interval_s: float = 3) -> Any:
    deadline = time.monotonic() + timeout_s
    last: Any = None
    while time.monotonic() < deadline:
        last = check()
        if last:
            return last
        time.sleep(interval_s)
    return last


def _targets(obs: ObservabilityStack) -> dict[str, dict[str, Any]]:
    status, body = _get(f"{obs.prometheus_url}/api/v1/targets?state=active")
    if status != 200 or not isinstance(body, dict):
        return {}
    return {t["labels"]["job"]: t for t in body["data"]["activeTargets"]}


def _query(obs: ObservabilityStack, promql: str) -> list[dict[str, Any]]:
    status, body = _get(f"{obs.prometheus_url}/api/v1/query?query={urllib.parse.quote(promql)}")
    if status != 200 or not isinstance(body, dict):
        return []
    result = body["data"]["result"]
    return result if isinstance(result, list) else []


def _post_otlp(obs: ObservabilityStack, path: str, payload: dict[str, Any]) -> str:
    """POST OTLP/HTTP JSON to the collector from inside the observability network (the collector
    publishes no port); the prometheus image ships busybox wget. Returns the response body."""
    proc = obs.compose(
        "exec",
        "-T",
        "prometheus",
        "wget",
        "-q",
        "-O",
        "-",
        "--header",
        "Content-Type: application/json",
        "--post-data",
        json.dumps(payload, separators=(",", ":")),
        f"http://otel-collector:4318{path}",
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout


def _attrs(values: dict[str, str]) -> list[dict[str, Any]]:
    return [{"key": key, "value": {"stringValue": value}} for key, value in values.items()]


@pytest.fixture(scope="module")
def observability_stack(
    docker_bin: str, scripts: tuple[ModuleType, ModuleType], module_home: Path
) -> Iterator[ObservabilityStack]:
    stack_mod, _ = scripts
    project = f"bctest-obs-{uuid.uuid4().hex[:10]}"
    token_file = stack_mod.ensure_metrics_token(stack_mod.metrics_token_path(module_home, project))
    stack = stack_mod.Stack(
        docker=docker_bin,
        root=REPO_ROOT,
        project=project,
        observability=True,
        ephemeral_ports=True,
        worker_id=project,
        metrics_token_file=token_file,
    )
    missing = stack_mod.missing_images(stack)
    if missing:
        pytest.skip(f"stack images missing ({', '.join(missing)}); run `just build-images`")
    password = secrets.token_urlsafe(18)  # throw-away Grafana admin password of this test stack
    record: dict[str, Any] = {"project": project, "timings_s": {}, "checks": {}, "completed": False}
    torn_down = False
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GF_ADMIN_PASSWORD", password)
        try:
            started = time.monotonic()
            info = stack_mod.up(stack, home=module_home, timeout_s=UP_TIMEOUT_S, mint=False)
            record["timings_s"]["compose_up_wait"] = round(time.monotonic() - started, 2)
            obs = ObservabilityStack(
                stack=stack,
                stack_mod=stack_mod,
                project=project,
                api_url=info["api_url"],
                prometheus_url=info["prometheus_url"],
                grafana_url=info["grafana_url"],
                grafana_auth="Basic " + base64.b64encode(f"admin:{password}".encode()).decode("ascii"),
                metrics_token_file=token_file,
                record=record,
            )
            yield obs

            started = time.monotonic()
            result = stack_mod.down(stack, volumes=True)
            record["timings_s"]["compose_down"] = round(time.monotonic() - started, 2)
            torn_down = True
            leftovers = stack_mod.leftover_resources(stack)
            record["leftovers"] = leftovers
            assert result["volumes_removed"] is True
            assert leftovers == {"containers": [], "networks": [], "volumes": []}
            ps = subprocess.run(
                [docker_bin, "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
            assert ps.stdout.split() == []
            record["completed"] = True
        finally:
            if not torn_down:
                try:
                    stack_mod.down(stack, volumes=True)
                except stack_mod.StackError as exc:
                    print(f"cleanup of {project} failed: {exc}")
            target_dir = os.environ.get(RECORD_DIR_ENV)
            if target_dir:
                path = Path(target_dir) / "observability.record.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")


@pytest.mark.req("FR-44", "FP-27", "NFR-25")
def test_prometheus_scrapes_every_target_and_loads_the_rules(observability_stack: ObservabilityStack) -> None:
    obs = observability_stack
    for url in (obs.prometheus_url, obs.grafana_url):
        assert url.startswith("http://127.0.0.1:")
    check = obs.compose("exec", "-T", "prometheus", "promtool", "check", "config", "/etc/prometheus/prometheus.yml")
    assert check.returncode == 0, check.stdout + check.stderr
    assert "SUCCESS" in check.stdout + check.stderr

    def all_up() -> dict[str, dict[str, Any]] | None:
        targets = _targets(obs)
        ok = all(targets.get(job, {}).get("health") == "up" for job in STATIC_TARGETS)
        return targets if ok else None

    started = time.monotonic()
    targets = _wait_for(all_up, SCRAPE_WAIT_S) or _targets(obs)
    obs.record["checks"]["targets"] = {job: t.get("health") for job, t in targets.items()}
    obs.record["timings_s"]["targets_up"] = round(time.monotonic() - started, 2)
    for job in STATIC_TARGETS:
        assert targets.get(job, {}).get("health") == "up", (job, targets.get(job, {}).get("lastError"))
    assert "bugclone-api" in targets, "the API scrape job (scrape.d/bugclone-api.yml) is not loaded"

    status, rules = _get(f"{obs.prometheus_url}/api/v1/rules")
    assert status == 200
    names = {rule["name"] for group in rules["data"]["groups"] for rule in group["rules"]}
    obs.record["checks"]["alert_rules"] = len(names)
    assert {"BugCloneTelemetryPipelineDown", "BugCloneWorkerHeartbeatStale", "BugCloneCleanupFailures"} <= names
    worker = _wait_for(lambda: _query(obs, 'bugclone_worker_heartbeat_age_seconds{job="bugclone-worker"}'), 60)
    assert worker, "the worker registry exports no heartbeat age"


@pytest.mark.req("FR-44", "FP-27")
def test_grafana_datasource_is_healthy_and_dashboards_are_provisioned(observability_stack: ObservabilityStack) -> None:
    obs = observability_stack
    auth = {"Authorization": obs.grafana_auth}

    def grafana_health() -> Any:
        status, body = _get(f"{obs.grafana_url}/api/health")
        return body if status == 200 else None

    health = _wait_for(grafana_health, 60)
    assert isinstance(health, dict) and health["database"] == "ok", health
    status, _ = _get(f"{obs.grafana_url}/api/search")
    assert status == 401, "Grafana must not serve anonymous requests"
    status, datasource = _get(f"{obs.grafana_url}/api/datasources/uid/{DATASOURCE_UID}/health", headers=auth)
    assert status == 200, datasource
    assert datasource["status"] == "OK", datasource
    status, found = _get(f"{obs.grafana_url}/api/search?type=dash-db", headers=auth)
    assert status == 200
    uids = {item["uid"] for item in found}
    obs.record["checks"]["grafana"] = {"datasource": datasource["status"], "dashboards": sorted(uids)}
    assert DASHBOARDS <= uids
    for uid in DASHBOARDS:
        status, dashboard = _get(f"{obs.grafana_url}/api/dashboards/uid/{uid}", headers=auth)
        assert status == 200
        panels = dashboard["dashboard"]["panels"]
        assert panels and all(p["datasource"]["uid"] == DATASOURCE_UID for p in panels if "datasource" in p)


@pytest.mark.req("FR-44", "TH-13", "FP-27")
def test_collector_accepts_otlp_and_redacts_before_prometheus(observability_stack: ObservabilityStack) -> None:
    obs = observability_stack
    probe = uuid.uuid4().hex[:12]
    now = time.time_ns()
    resource = {"attributes": _attrs({"service.name": "bctest-e2e-probe"})}
    sensitive = {
        "user.email": "probe-user@example.test",
        "bctest.api_key": "synthetic-not-a-real-key",
        "http.request.header.authorization": "Bearer synthetic-not-a-token",
    }
    metrics = {
        "resourceMetrics": [
            {
                "resource": resource,
                "scopeMetrics": [
                    {
                        "scope": {"name": "bctest"},
                        "metrics": [
                            {
                                "name": "bctest_probe_value",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "asDouble": 1.0,
                                            "timeUnixNano": str(now),
                                            "attributes": _attrs({"probe.id": probe, **sensitive}),
                                        }
                                    ]
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
    span_id, trace_id = secrets.token_hex(8), secrets.token_hex(16)
    traces = {
        "resourceSpans": [
            {
                "resource": resource,
                "scopeSpans": [
                    {
                        "scope": {"name": "bctest"},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": span_id,
                                "name": "bctest-probe",
                                "kind": 1,
                                "startTimeUnixNano": str(now - 1_000_000),
                                "endTimeUnixNano": str(now),
                                "attributes": _attrs({"probe.id": probe, **sensitive}),
                            }
                        ],
                    }
                ],
            }
        ]
    }
    _post_otlp(obs, "/v1/traces", traces)
    _post_otlp(obs, "/v1/metrics", metrics)

    series = _wait_for(lambda: _query(obs, f'bctest_probe_value{{probe_id="{probe}"}}'), SCRAPE_WAIT_S)
    obs.record["checks"]["otlp"] = {"probe_series": len(series or [])}
    assert series, "the OTLP metric did not reach Prometheus through the collector"

    # The collector's own telemetry (job otel-collector, :8888) counts the accepted spans; the metric
    # name carries the exporter's suffixes, so match it by prefix and record what was found.
    def accepted_spans() -> float:
        found = _query(obs, '{__name__=~"otelcol_receiver_accepted_spans.*", job="otel-collector"}')
        obs.record["checks"]["otlp"]["span_metrics"] = sorted({s["metric"]["__name__"] for s in found})
        return sum(float(s["value"][1]) for s in found)

    spans = _wait_for(accepted_spans, SCRAPE_WAIT_S)
    obs.record["checks"]["otlp"]["accepted_spans"] = spans
    assert spans >= 1, f"the collector reported no accepted OTLP span: {obs.record['checks']['otlp']}"
    labels = series[0]["metric"]
    assert labels["job"] == "bctest-e2e-probe"
    leaked = {key for key in labels if key in ("user_email", "bctest_api_key", "http_request_header_authorization")}
    assert not leaked, f"sensitive attributes reached Prometheus: {sorted(leaked)}"
    assert not any(value in labels.values() for value in sensitive.values())


@pytest.mark.req("FR-44", "FP-27", "NFR-25")
def test_prometheus_scrapes_the_api_with_the_metrics_token(observability_stack: ObservabilityStack) -> None:
    obs = observability_stack
    token = obs.metrics_token_file.read_text(encoding="utf-8").strip()
    status, _ = _get(f"{obs.api_url}/metrics", headers={"Authorization": f"Bearer {token}"})
    anonymous, _ = _get(f"{obs.api_url}/metrics")
    obs.record["checks"]["api_metrics"] = {"with_scrape_token": status, "anonymous": anonymous}
    assert anonymous in (401, 403), "the API's /metrics must not be public"

    def api_target() -> dict[str, Any] | None:
        target = _targets(obs).get("bugclone-api")
        return target if target and target.get("health") in ("up", "down") else None

    target = _wait_for(api_target, SCRAPE_WAIT_S) or {}
    obs.record["checks"]["api_target"] = {"health": target.get("health"), "error": target.get("lastError")}
    if status != 200:
        pytest.skip(API_SCRAPE_SKIP.format(status=f"{target.get('health')} ({target.get('lastError')})"))
    up = _wait_for(lambda: _targets(obs).get("bugclone-api", {}).get("health") == "up", SCRAPE_WAIT_S)
    assert up, _targets(obs).get("bugclone-api")
    series = _wait_for(lambda: _query(obs, 'count({job="bugclone-api"})'), SCRAPE_WAIT_S)
    assert series and float(series[0]["value"][1]) > 1
