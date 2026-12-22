# SPDX-License-Identifier: Apache-2.0
"""``bugclone-bench`` command line: list, validate, run (blocked paths), report, micro, baseline, schema."""

from __future__ import annotations

import functools
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import bugclone_sdk
from bugclone_bench.cli import EXIT_BLOCKED, EXIT_FAILED, EXIT_OK, EXIT_USAGE, main
from bugclone_bench.results import BenchReport, ResultStatus
from bugclone_sdk import NO_RETRY

GOLDEN = Path(__file__).parent / "golden"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.req("FP-29")
def test_list_json_selects_by_pattern_split_and_app(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["list", "--json", "--case", "order-overshipment--*", "--split", "holdout"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["cases"] and all(c["split"] == "holdout" for c in payload["cases"])
    assert all(c["id"].startswith("order-overshipment--") for c in payload["cases"])
    assert payload["scenarios"] and all(s["suite"] == "discovery-bench" for s in payload["scenarios"])
    assert main(["list", "--json", "--suite", "bugclone-bench", "--case", "order-overshipment--*"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["scenarios"] == []
    assert main(["list", "--app", "warehouse-crm", "--suite", "discovery-bench"]) == EXIT_OK
    text = capsys.readouterr().out
    assert "discovery-bench" in text and "wh-allocation--model-based-s1" in text


@pytest.mark.req("FP-29", "BD-22")
def test_validate_and_schema_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "--no-datasets", "--json"]) == EXIT_OK
    checks = json.loads(capsys.readouterr().out)
    assert {c["suite"] for c in checks} == {"bugclone-bench", "discovery-bench"}
    assert all(not c["issues"] for c in checks)
    assert main(["schema", "--check"]) == EXIT_OK
    assert main(["schema"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out.split("schemas are up to date\n")[-1])["title"] == "BenchReport"


@pytest.mark.req("FP-29")
def test_run_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "--case", "no-such-case-*"]) == EXIT_USAGE
    assert "nothing selected" in capsys.readouterr().err
    assert main(["run", "--in-process", "--api-url", "http://127.0.0.1:1"]) == EXIT_USAGE
    assert main(["run", "--approve-build-egress", "--case", "order-overshipment--base"]) == EXIT_USAGE
    assert "--approve-build-egress needs --approve" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["run", "--micro", "nope"])


@pytest.mark.req("FP-29", "NFR-03")
def test_run_against_an_unreachable_stack_writes_a_blocked_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The SDK retries refused connections with backoff; one attempt is enough to prove the BLOCKED path.
    monkeypatch.setattr(bugclone_sdk, "BugCloneClient", functools.partial(bugclone_sdk.BugCloneClient, retry=NO_RETRY))
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--api-url",
            f"http://127.0.0.1:{free_port()}",
            "--case",
            "order-overshipment--base",
            "--label",
            "unreachable",
            "--out",
            str(out),
            "--no-baseline",
        ]
    )
    assert code == EXIT_BLOCKED
    report = BenchReport.model_validate_json((out / "unreachable.json").read_text(encoding="utf-8"))
    assert report.reproduction is not None
    case = report.reproduction.cases[0]
    assert case.status == ResultStatus.BLOCKED and case.blocked_reason == "the BugClone API is not reachable"
    assert (out / "unreachable.md").is_file()
    assert report.environment.api_url is not None and report.environment.api_url.startswith("http://127.0.0.1:")
    assert "every selected item was BLOCKED" in capsys.readouterr().err


@pytest.mark.req("FP-29", "G-08")
def test_report_renders_and_recompares(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "golden-report.json"
    source.write_text((GOLDEN / "report.json").read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["report", str(source)]) == EXIT_OK
    assert capsys.readouterr().out.startswith("# BugClone benchmark report: golden")
    out = tmp_path / "rendered"
    assert main(["report", str(source), "--baseline", str(GOLDEN / "baseline.json"), "--out", str(out)]) == EXIT_OK
    assert (out / "golden-report.md").read_text(encoding="utf-8").count("REGRESSION") >= 1


@pytest.mark.req("FP-29")
def test_baseline_refuses_simulated_reports_and_writes_measured_ones(tmp_path: Path) -> None:
    simulated = tmp_path / "sim.json"
    simulated.write_text((GOLDEN / "report.json").read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["baseline", "--from", str(simulated), "--out", str(tmp_path / "b.json")]) == EXIT_USAGE
    report = BenchReport.model_validate_json(simulated.read_text(encoding="utf-8"))
    measured = tmp_path / "measured.json"
    measured.write_text(report.model_copy(update={"simulated": False}).model_dump_json(), encoding="utf-8")
    target = tmp_path / "b.json"
    assert main(["baseline", "--from", str(measured), "--out", str(target), "--note", "test"]) == EXIT_OK
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["schema_version"] == "bugclone.bench-baseline.v1" and written["notes"] == ["test"]
    assert written["metrics"]["micro.oracle.evaluations_per_s"] == 2000.0
    assert main(["baseline", "--from", str(measured), "--out", str(target), "--merge", "--note", "again"]) == EXIT_OK
    assert json.loads(target.read_text(encoding="utf-8"))["notes"] == ["test", "again"]


@pytest.mark.req("FP-29")
def test_micro_quick_command_writes_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["micro", "--quick", "--only", "oracle,privacy", "--out", str(tmp_path), "--label", "m", "--no-baseline"]
    )
    assert code == EXIT_OK
    report = BenchReport.model_validate_json((tmp_path / "m.json").read_text(encoding="utf-8"))
    assert [m.name for m in report.micro] == ["oracle", "privacy"] and all(m.quick for m in report.micro)
    assert report.reproduction is None and report.discovery is None
    assert "oracle: OK (quick)" in capsys.readouterr().out


@pytest.mark.req("FP-29")
def test_module_entry_point_runs() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "bugclone_bench", "--version"], capture_output=True, text=True, timeout=120, check=False
    )
    assert proc.returncode == 0 and proc.stdout.startswith("bugclone-bench ")
    proc = subprocess.run(
        [sys.executable, "-m", "bugclone_bench", "schema", "--check"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    assert EXIT_FAILED == 1


@pytest.mark.req("FP-29")
def test_in_process_run_without_the_orchestrator_exits_blocked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from bugclone_bench.backends import inprocess

    monkeypatch.setattr(inprocess, "module_available", lambda name: name != inprocess.ORCHESTRATOR)
    out = tmp_path / "ip"
    args = ["run", "--in-process", "--case", "order-overshipment--base", "--label", "ip", "--out", str(out)]
    assert main([*args, "--no-baseline"]) == EXIT_BLOCKED
    report = BenchReport.model_validate_json((out / "ip.json").read_text(encoding="utf-8"))
    assert report.reproduction is not None
    blocked = report.reproduction.cases[0]
    assert blocked.blocked_reason and "bugclone_orchestrator" in blocked.blocked_reason
    assert blocked.remediation


@pytest.mark.req("FP-29")
def test_the_build_egress_note_states_permission_not_that_approvals_happened() -> None:
    """The flag lets the operator's benchmark approve build egress when a run asks for it; the report
    must not claim that approvals were decided (a run that never asked decided none)."""
    import argparse

    from bugclone_bench.cli import build_egress_notes

    assert build_egress_notes(argparse.Namespace(approve_build_egress=False, approve=True)) == []
    (note,) = build_egress_notes(argparse.Namespace(approve_build_egress=True, approve=True))
    assert "were decided" not in note
    assert "allowed to approve ENABLE_DEPENDENCY_EGRESS" in note and "when a run or campaign requested it" in note
    assert "runtime sandboxes stayed on internal networks" in note


@pytest.mark.req("FP-29", "FT-25")
def test_the_in_process_worker_runs_as_many_cases_as_the_runner_drives() -> None:
    """Regression (BugCloneBench 2026-12-21, revenue cases): --concurrency drove three cases at once,
    but the in-process worker ran one run at a time. The other runs waited in the queue while their
    case timeout ran, and their queue time counted into time to verdict (full.reproduction_p95)."""
    from bugclone_bench.backends.inprocess import InProcessBackend
    from bugclone_bench.cli import _make_backend, build_parser

    args = build_parser().parse_args(["run", "--in-process", "--concurrency", "3"])
    backend = _make_backend(args)
    assert isinstance(backend, InProcessBackend)
    assert backend._concurrency == 3
