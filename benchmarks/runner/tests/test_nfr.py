# SPDX-License-Identifier: Apache-2.0
"""NFR measurement benchmarks (NFR-02 API latency, NFR-09 dataset scale, NFR-11 engine speedup).

Unit tests cover the statistics, verdicts, generators and reports; the slow tests start the real
API (SQLite in a temporary home; PostgreSQL in a ``bctest-pg-*`` container) or the engine image.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bugclone_bench.cli import EXIT_USAGE, main
from bugclone_bench.nfr import api_latency, dataset_scale, engine_speedup
from bugclone_bench.nfr.common import (
    NFR_REPORT_SCHEMA,
    NfrReport,
    free_port,
    host_facts,
    latency_stats,
    now,
    write_nfr_report,
)


def _report(**overrides: Any) -> NfrReport:
    fields: dict[str, Any] = {
        "requirement": "NFR-02",
        "title": "t",
        "run_label": "unit",
        "started_at": now(),
        "finished_at": now(),
        "command": "python -m bugclone_bench nfr api-latency",
        "host": host_facts(probe_docker=False),
        "method": ["m"],
        "parameters": {},
        "results": {},
        "verdict": "PASS",
        "verdict_reason": "r",
        "notes": ["n"],
    }
    fields.update(overrides)
    return NfrReport(**fields)


# ------------------------------------------------------------------------------ common
@pytest.mark.req("NFR-02")
def test_latency_percentiles_interpolate_linearly() -> None:
    stats = latency_stats([float(v) for v in range(1, 101)], errors=2)
    assert stats.count == 100 and stats.errors == 2
    assert stats.min_ms == 1.0 and stats.max_ms == 100.0 and stats.mean_ms == 50.5
    assert stats.p50_ms == pytest.approx(50.5)
    assert stats.p95_ms == pytest.approx(95.05)
    assert stats.p99_ms == pytest.approx(99.01)
    empty = latency_stats([])
    assert empty.count == 0 and empty.p95_ms is None


@pytest.mark.req("NFR-02")
def test_free_port_never_returns_a_product_port() -> None:
    for _ in range(5):
        assert free_port() not in (7460, 7461, 7462)


@pytest.mark.req("NFR-02", "NFR-09", "NFR-11")
def test_reports_are_written_as_json_and_markdown_with_host_facts(tmp_path: Path) -> None:
    report = _report()
    json_path, md_path = write_nfr_report(report, tmp_path, "# r", stem="x")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == NFR_REPORT_SCHEMA and data["requirement"] == "NFR-02"
    assert data["executed_by"].startswith("automated agent") and "not a maintainer review" in data["executed_by"]
    assert data["host"]["python"] and data["host"]["logical_cpus"]
    assert md_path.read_bytes() == b"# r\n", "UTF-8, LF, one trailing newline"


# ------------------------------------------------------------------------------ NFR-02
def _samples(ms: float, n: int, status: int = 200) -> list[api_latency.Sample]:
    return [api_latency.Sample(endpoint=api_latency.ENDPOINTS[i % 2][0], ms=ms, status=status) for i in range(n)]


@pytest.mark.req("NFR-02")
def test_latency_verdict_requires_p95_within_target_and_no_errors() -> None:
    ok = api_latency.summarize(_samples(12.0, 40), wall_s=2.0)
    assert ok["overall"]["count"] == 40 and ok["throughput_rps"] == 20.0 and ok["status_codes"] == {"200": 40}
    assert api_latency.variant_verdict(ok)[0] == "PASS"

    slow = api_latency.summarize(_samples(301.0, 40), wall_s=2.0)
    verdict, reason = api_latency.variant_verdict(slow)
    assert verdict == "FAIL" and "> 300 ms" in reason

    with_errors = api_latency.summarize(_samples(5.0, 39) + _samples(5.0, 1, status=429), wall_s=1.0)
    verdict, reason = api_latency.variant_verdict(with_errors)
    assert verdict == "FAIL" and "1 non-2xx" in reason
    assert with_errors["status_codes"] == {"200": 39, "429": 1}

    one_slow_endpoint = api_latency.summarize(
        [api_latency.Sample(endpoint="a", ms=10.0, status=200) for _ in range(95)]
        + [api_latency.Sample(endpoint="b", ms=400.0, status=200) for _ in range(5)],
        wall_s=1.0,
    )
    assert one_slow_endpoint["overall"]["p95_ms"] <= 300
    assert api_latency.variant_verdict(one_slow_endpoint)[0] == "FAIL", "every endpoint must meet the target"


@pytest.mark.req("NFR-02")
def test_latency_overall_verdict_keeps_blocked_variants_visible() -> None:
    passed = {"database": "sqlite", "status": "PASS"}
    failed = {"database": "postgres", "status": "FAIL"}
    blocked = {"database": "postgres", "status": "BLOCKED"}
    assert api_latency.overall_verdict([passed, dict(passed, database="postgres")])[0] == "PASS"
    assert api_latency.overall_verdict([passed, failed]) == ("FAIL", "target missed on: postgres")
    assert api_latency.overall_verdict([passed, blocked]) == ("PARTIAL", "passed where measured; BLOCKED: postgres")
    assert api_latency.overall_verdict([blocked])[0] == "BLOCKED"


@pytest.mark.req("NFR-02")
def test_latency_markdown_lists_every_endpoint_and_the_blocked_remediation() -> None:
    summary = api_latency.summarize(_samples(10.0, 20), wall_s=1.0)
    variants = [
        {"database": "sqlite", "database_server": "SQLite", "status": "PASS", "reason": "ok", "seed_s": 1.0,
         "population": {"cases": 100}, **summary},
        {"database": "postgres", "status": "BLOCKED", "reason": "docker daemon not reachable",
         "remediation": "start Docker"},
    ]  # fmt: skip
    text = api_latency.render_markdown(_report(results={"variants": variants}, verdict="PARTIAL"))
    assert "| **all endpoints** | 20 | 0 |" in text
    for name, _ in api_latency.ENDPOINTS[:2]:
        assert name in text
    assert "Remediation: start Docker" in text and "automated agent" in text


# ------------------------------------------------------------------------------ NFR-09
@pytest.mark.req("NFR-11", "NFR-09")
def test_docker_output_is_decoded_as_utf8_whatever_the_console_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """`docker build` progress is UTF-8; decoding it with the Windows code page (cp1252) crashed the
    reader thread and lost the output. Bytes that are not UTF-8 are replaced, never fatal."""
    from bugclone_bench.nfr import common

    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(kwargs)
        raw = b"step \xe2\x9c\x93 done \x81"
        text = raw.decode(kwargs.get("encoding") or "cp1252", kwargs.get("errors") or "strict")
        return subprocess.CompletedProcess(argv, 0, stdout=text, stderr="")

    monkeypatch.setattr(common.subprocess, "run", fake_run)
    proc = common.docker("build", ".")
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"
    assert proc.stdout == "step \u2713 done \ufffd"


@pytest.mark.req("NFR-02")
def test_seeding_waits_out_the_api_rate_limit_and_still_fails_on_other_errors() -> None:
    """Seeding 100 cases with their runs sends ~200 writes from one principal, above the API's
    burst; the seeder honours ``Retry-After`` on 429 (bounded) instead of blocking the variant."""
    import asyncio

    import httpx

    calls: list[str] = []
    slept: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/limited") and len(calls) < 3:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": "QUOTA_EXCEEDED"}})
        if request.url.path.endswith("/broken"):
            return httpx.Response(409, json={"error": {"code": "CONFLICT"}})
        if request.url.path.endswith("/always"):
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": "QUOTA_EXCEEDED"}})
        return httpx.Response(201, json={"id": "x-1"})

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    async def scenario() -> None:
        async with httpx.AsyncClient(base_url="http://api.test", transport=httpx.MockTransport(handler)) as client:
            assert await api_latency._post(client, "/limited", {}, "k1", sleep=fake_sleep) == {"id": "x-1"}
            assert slept == [2.0, 2.0] and len(calls) == 3
            with pytest.raises(api_latency.VariantBlocked, match="HTTP 409 CONFLICT"):
                await api_latency._post(client, "/broken", {}, "k2", sleep=fake_sleep)
            slept.clear()
            with pytest.raises(api_latency.VariantBlocked, match="HTTP 429 QUOTA_EXCEEDED"):
                await api_latency._post(client, "/always", {}, "k3", sleep=fake_sleep)
            assert len(slept) == api_latency.SEED_RETRIES

    asyncio.run(scenario())


@pytest.mark.req("NFR-09")
def test_dataset_generator_has_the_profile_shape_and_exactly_one_orphan() -> None:
    from bugclone_engine import reference

    schema = dataset_scale.build_schema(10)
    fixture = dataset_scale.build_fixture(10, 5_000)
    assert len(schema["tables"]) == 10 and len(fixture["tables"]) == 10
    assert sum(len(rows) for rows in fixture["tables"].values()) == 5_000
    assert all("foreign_keys" in t for t in schema["tables"][1:]) and "foreign_keys" not in schema["tables"][0]
    result = reference.validate_dict(schema, fixture)
    assert result["valid"] is False and len(result["violations"]) == 1
    roots = dataset_scale.deepest_roots(fixture, 10, 10)
    assert len(roots) == 10 and all(r["table"] == "public.t009" for r in roots)
    assert dataset_scale.PROFILES == {"small": (10, 50_000), "medium": (100, 1_000_000)}, "Master NFR-09 sizes"


@pytest.mark.req("NFR-09")
def test_dataset_markdown_renders_failures_and_probes() -> None:
    profiles = [
        {"profile": "small", "tables": 10, "rows": 50_000, "fixture_json_bytes": 4 * 1024**2, "fixture_build_s": 0.1,
         "operations": {"graph.validate": {"seconds": 0.5, "violations": 1}, "graph.closure": {"seconds": 0.2,
         "row_count": 30}, "reduce.next_candidate": {"seconds": 0.9}}, "reference": {"graph.validate":
         {"python_s": 1.0, "agree": True}}, "limit_probe": {"refused": True, "code": "INVALID_INPUT"},
         "status": "PASS", "reason": "ok", "errors": []},
        {"profile": "medium", "tables": 100, "rows": 1_000_000, "operations": {}, "reference": {},
         "limit_probe": {}, "status": "FAIL", "reason": "BUDGET", "errors": ["BUDGET: too slow"]},
    ]  # fmt: skip
    text = dataset_scale.render_markdown(_report(requirement="NFR-09", results={"profiles": profiles}))
    assert "| small | 10 | 50,000 | 4.0 MiB | 0.5 | 0.2 (30) | 0.9 |" in text
    assert "refused INVALID_INPUT" in text and "NOT refused" in text and "error: BUDGET: too slow" in text


# ------------------------------------------------------------------------------ NFR-11
def _row(rows: int, op: str, speedup: float, agree: bool = True) -> dict[str, Any]:
    return {
        "rows": rows,
        "operation": op,
        "rust_process_s": 1.0,
        "rust_roundtrip_s": 1.1,
        "python_s": speedup,
        "speedup": speedup,
        "meets_target": speedup >= 2.0,
        "agree": agree,
        "rust_peak_rss_bytes": 2 * 1024**2,
        "python_peak_bytes": None,
    }


@pytest.mark.req("NFR-11")
def test_engine_verdict_is_decided_at_the_largest_size_and_lists_every_shortfall() -> None:
    bench = {"results": [_row(10_000, "graph.closure", 1.6), _row(1_000_000, "graph.closure", 2.2)]}
    verdict, reason, below = engine_speedup.evaluate(bench)
    assert verdict == "PASS" and "1,000,000 rows" in reason
    assert below == ["graph.closure at 10,000 rows: 1.60x"], "shortfalls at small sizes are reported"

    slow = {"results": [_row(1_000_000, "graph.validate", 2.5), _row(1_000_000, "graph.closure", 1.9)]}
    assert engine_speedup.evaluate(slow)[0] == "FAIL"
    disagree = {"results": [_row(1_000_000, "graph.validate", 3.0, agree=False)]}
    assert engine_speedup.evaluate(disagree)[:2] == ("FAIL", "Rust and Python disagree on graph.validate@1000000")
    assert engine_speedup.evaluate({"status": "BLOCKED", "reason": "no engine"})[:2] == ("BLOCKED", "no engine")


@pytest.mark.req("NFR-11")
def test_engine_markdown_marks_rows_below_target() -> None:
    bench = {"platform": "Linux", "python": "3.12.12", "results": [_row(10_000, "graph.closure", 1.6)]}
    text = engine_speedup.render_markdown(_report(requirement="NFR-11", results={"bench": bench}))
    assert "| 10,000 | graph.closure | 1.0 | 1.1 | 1.6 | 1.60x | no | yes | 2 MiB | n/a |" in text


@pytest.mark.req("NFR-11")
def test_engine_measurement_is_blocked_without_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_speedup, "docker_available", lambda: "docker CLI not found")
    monkeypatch.setattr(engine_speedup, "docker", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    report = engine_speedup.measure((10_000,), 1, run_label="u", command="c")
    assert report.verdict == "BLOCKED" and "docker CLI not found" in report.verdict_reason


# ------------------------------------------------------------------------------ CLI
@pytest.mark.req("NFR-02", "NFR-09", "NFR-11")
def test_nfr_cli_rejects_bad_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (
        ["nfr", "dataset-scale", "--profiles", "huge"],
        ["nfr", "engine", "--sizes", "5"],
        ["nfr", "api-latency", "--clients", "0"],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == EXIT_USAGE


# ------------------------------------------------------------------------------ real runs
@pytest.mark.slow
@pytest.mark.req("NFR-02")
def test_api_latency_against_the_real_api_on_sqlite(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "nfr", "api-latency", "--db", "sqlite", "--clients", "3", "--cases", "6", "--requests", "15",
            "--warmup", "2", "--rate", "0", "--out", str(tmp_path), "--label", "lat",
        ]
    )  # fmt: skip
    data = json.loads((tmp_path / "lat.json").read_text(encoding="utf-8"))
    variant = data["results"]["variants"][0]
    assert variant["status"] in ("PASS", "FAIL"), variant.get("reason")
    assert variant["population"] == {"projects": 1, "cases": 6, "runs": 6, "client_principals": 3}
    assert variant["overall"]["count"] == 45 and variant["overall"]["errors"] == 0, variant["status_codes"]
    assert set(variant["endpoints"]) == {name for name, _ in api_latency.ENDPOINTS}
    assert code in (0, 1)
    assert "lat.md" in capsys.readouterr().out


def _docker_ready() -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI is not installed")
    if subprocess.run([docker, "info"], capture_output=True, timeout=60, check=False).returncode != 0:
        pytest.skip("Docker engine is not reachable")


@pytest.mark.docker
@pytest.mark.slow
@pytest.mark.req("NFR-02")
def test_api_latency_against_postgres_cleans_up_its_container(tmp_path: Path) -> None:
    _docker_ready()
    if subprocess.run(
        ["docker", "image", "inspect", api_latency.POSTGRES_IMAGE], capture_output=True, timeout=60, check=False
    ).returncode:
        pytest.skip(f"{api_latency.POSTGRES_IMAGE} is not pulled")
    config = api_latency.LoadConfig(clients=2, cases=4, requests_per_client=10, warmup_per_client=2, rate_per_client=0)
    import asyncio

    variant = asyncio.run(api_latency.run_variant("postgres", config))
    assert variant["status"] in ("PASS", "FAIL"), variant.get("reason")
    assert variant["database_server"] and "PostgreSQL" in variant["database_server"]
    assert variant["overall"]["errors"] == 0, variant["status_codes"]
    left = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "name=bctest-pg-", "--filter", "label=org.bugclone.test=nfr-bench"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    ).stdout.strip()
    assert left == "", "the bctest-pg container is removed"


@pytest.mark.docker
@pytest.mark.slow
@pytest.mark.req("NFR-09")
def test_dataset_scale_profile_runs_through_the_engine_container(monkeypatch: pytest.MonkeyPatch) -> None:
    _docker_ready()
    image = os.environ.get(dataset_scale.ENV_IMAGE) or "bugclone/engine:dev"
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=60, check=False).returncode:
        pytest.skip(f"engine image {image} is not built")
    monkeypatch.delenv(dataset_scale.ENV_BIN, raising=False)
    monkeypatch.setenv(dataset_scale.ENV_IMAGE, image)
    import asyncio

    result = asyncio.run(dataset_scale.run_profile("tiny", 5, 2_000, check_reference=True))
    assert result["status"] == "PASS", result
    assert result["operations"]["graph.validate"]["violations"] == 1
    assert result["limit_probe"]["refused"] is True
    assert all(entry["agree"] for entry in result["reference"].values())
