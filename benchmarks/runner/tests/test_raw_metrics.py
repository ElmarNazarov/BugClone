# SPDX-License-Identifier: Apache-2.0
"""Anonymised raw per-case metrics export (Master §19.7 gate: public methodology and raw sanitized
metrics; FP-29, BD-22)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from bugclone_bench import raw_metrics
from bugclone_bench.report import write_report
from bugclone_bench.results import BenchReport, ResultStatus
from bugclone_bench.runner import RunConfig, run_benchmark

from .conftest import FIXED_START, FakeBackend, fixed_env

ITEMS = [
    "order-overshipment--base",
    "order-flaky-coinflip",
    "order-missing-service",
    "invoice-null-discount--base",
    "wh-allocation--model-based-s1",
    "wh-clean--s1",
]
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
SECRETS = [
    "alice",
    "build-host-7",
    "corp.example",
    "10.1.2.3",
    TOKEN,
    "C:\\Users",
    "/home/runner",
    "Jane Doe",
    "run-0001",
    "camp-0",
    "alice@example.com",
]


async def _leaky_report() -> BenchReport:
    backend = FakeBackend(errors={"order-missing-service"})
    config = RunConfig(patterns=ITEMS, seed=42, run_label="laptop-of-alice", probe_docker=False)
    report = await run_benchmark(config, backend, clock=lambda: FIXED_START, env=fixed_env())
    assert report.reproduction is not None and report.discovery is not None
    cases = []
    for case in report.reproduction.cases:
        update: dict[str, object] = {"capsule_id": "cap-secret-1"}
        if case.status == ResultStatus.ERROR:
            update["error"] = (
                f"POST http://build-host-7.corp.example:7460/v1/runs failed from C:\\Users\\alice\\bench\\x.py "
                f"with token {TOKEN} (owner alice@example.com, host 10.1.2.3)"
            )
        if case.signature is not None:
            update["signature"] = case.signature.model_copy(update={"stable_markers": ["customer=Jane Doe"]})
        update["privacy"] = case.privacy.model_copy(update={"checked": ["/home/runner/work/x/report.json"]})
        cases.append(case.model_copy(update=update))
    scenarios = [
        s.model_copy(update={"blocked_reason": "missing /home/runner/work/BugClone/.bugclone/token"})
        for s in report.discovery.scenarios
    ]
    env = report.environment.model_copy(update={"api_url": "http://10.1.2.3:7460", "docker_server": "29.7.2"})
    return report.model_copy(
        update={
            "environment": env,
            "reproduction": report.reproduction.model_copy(update={"cases": cases}),
            "discovery": report.discovery.model_copy(update={"scenarios": scenarios}),
            "limitations": [*report.limitations, "operator note from C:\\Users\\alice\\notes.txt"],
        }
    )


@pytest.mark.req("FP-29", "BD-22", "FT-25")
async def test_export_keeps_every_metric_and_drops_identifying_fields() -> None:
    report = await _leaky_report()
    data = raw_metrics.export(report, extra_terms=["alice", "build-host-7"])
    text = json.dumps(data)
    for secret in SECRETS:
        assert secret not in text, secret
    assert data["schema_version"] == raw_metrics.RAW_SCHEMA
    assert data["source_schema"] == "bugclone.bench-report.v1"
    assert data["seed"] == 42 and data["simulated"] is True
    assert "api_url" not in data["environment"]
    assert data["environment"]["git_commit"] == "0" * 40, "the public commit id is kept"
    assert data["environment"]["docker_server"] == "29.7.2"
    assert report.reproduction is not None and report.discovery is not None
    assert [c["case_id"] for c in data["cases"]] == [c.case_id for c in report.reproduction.cases]
    assert [s["scenario_id"] for s in data["scenarios"]] == [s.scenario_id for s in report.discovery.scenarios]
    by_id = {c["case_id"]: c for c in data["cases"]}
    base = by_id["order-overshipment--base"]
    source = next(c for c in report.reproduction.cases if c.case_id == "order-overshipment--base")
    assert base["verdict"] == "VERIFIED_REPRODUCTION"
    assert base["time_to_verdict_s"] == source.timing.time_to_verdict_s
    assert base["baseline_rows"] == source.dataset.baseline_rows and base["final_rows"] == source.dataset.final_rows
    assert base["read_latency_ms"] == source.timing.read_latency_ms
    assert base["verdict_correct"] is True and base["false_verified"] is False
    for removed in ("run_id", "capsule_id", "stable_markers", "checked", "reference_digest"):
        assert removed not in base
    error = by_id["order-missing-service"]["error"]
    assert error and "<" in error, "free text is kept in scrubbed form"
    assert [g["id"] for g in data["gates"]] == [g.id for g in report.gates]
    scenario = data["scenarios"][0]
    assert "campaign_id" not in scenario
    assert all("finding_id" not in f for f in scenario["findings"])


@pytest.mark.req("FP-29")
@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("open D:\\Alex\\Work\\x failed", "D:\\Alex"),
        ("cannot read /var/lib/bugclone/home/token", "/var/lib"),
        ("see https://ci.internal.example/job/1", "ci.internal.example"),
        ("connect 192.168.10.20:5432 refused", "192.168.10.20"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345", "abcdefghijklmnopqrstuvwxyz012345"),
        ("token bc_0123456789abcdef0123456789abcdef", "0123456789abcdef0123456789abcdef"),
        ("mail ops@example.org now", "ops@example.org"),
        ("worker on db-host.lan:7460 died", "db-host.lan"),
    ],
)
def test_scrub_removes_paths_hosts_and_tokens(text: str, leak: str) -> None:
    assert leak not in raw_metrics.scrub(text)


@pytest.mark.req("FP-29")
def test_scrub_keeps_benchmark_vocabulary() -> None:
    text = "approval LAUNCH_PLAN pending: pass --approve (case order-overshipment--base, HTTP 409)"
    assert raw_metrics.scrub(text) == text
    assert raw_metrics.scrub(None) is None
    assert len(raw_metrics.scrub("x" * 5000) or "") <= raw_metrics.MAX_TEXT + 1


@pytest.mark.req("FP-29")
def test_find_leaks_reports_terms_and_absolute_paths() -> None:
    assert raw_metrics.find_leaks('{"a": "fine"}', ["alice"]) == []
    assert raw_metrics.find_leaks('{"a": "alice was here"}', ["alice"]) == ["alice"]
    assert raw_metrics.find_leaks('{"a": "C:\\\\Users\\\\x"}', []) != []


@pytest.mark.req("FP-29", "BD-22")
async def test_cli_writes_json_and_csv_without_leaks(tmp_path: Path) -> None:
    report = await _leaky_report()
    json_path, _ = write_report(report, tmp_path / "in", stem="leaky")
    out = tmp_path / "out"
    code = raw_metrics.main(
        [str(json_path), "--out", str(out), "--redact-term", "alice", "--redact-term", "build-host-7"]
    )
    assert code == 0
    files = sorted(p.name for p in out.iterdir())
    assert files == ["leaky.cases.csv", "leaky.raw-metrics.json", "leaky.scenarios.csv"]
    for path in out.iterdir():
        content = path.read_text(encoding="utf-8")
        for secret in SECRETS:
            assert secret not in content, (path.name, secret)
    with (out / "leaky.cases.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert report.reproduction is not None
    assert len(rows) == len(report.reproduction.cases)
    assert list(rows[0])[:3] == ["suite_id", "case_id", "template_id"]
    assert raw_metrics.main([str(tmp_path / "missing.json"), "--out", str(out)]) == 2


@pytest.mark.req("FP-29")
async def test_cli_refuses_to_write_when_a_term_survives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _leaky_report()
    json_path, _ = write_report(report, tmp_path / "in", stem="leaky")
    monkeypatch.setattr(raw_metrics, "scrub", lambda text, terms=(): text)  # a broken scrubber must not publish
    out = tmp_path / "out"
    assert raw_metrics.main([str(json_path), "--out", str(out), "--redact-term", "alice"]) == 1
    assert not out.exists() or not any(out.iterdir())
