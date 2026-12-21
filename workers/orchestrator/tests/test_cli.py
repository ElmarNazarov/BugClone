# SPDX-License-Identifier: Apache-2.0
"""Command line (INTERFACES 3): JSON output, honest BLOCKED results and exit codes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from bugclone_api.bootstrap import bootstrap
from bugclone_api.settings import Settings
from bugclone_domain.enums import ExitCode
from bugclone_orchestrator.cli import main
from bugclone_orchestrator.temporal import temporal_status

TEMPORAL_INSTALLED = importlib.util.find_spec("temporalio") is not None


@pytest.mark.req("NFR-12")
@pytest.mark.skipif(TEMPORAL_INSTALLED, reason="temporalio is installed: the worker would start")
def test_temporal_worker_reports_blocked_with_remediation_when_temporalio_is_missing(tmp_path: Path) -> None:
    status = temporal_status()
    assert not status.available and status.remediation
    proc = subprocess.run(
        [sys.executable, "-m", "bugclone_orchestrator", "temporal-worker", "--home", str(tmp_path / "home")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == int(ExitCode.INFRA_OR_CONFIG), proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["backend"] == "temporal" and payload["status"] == "BLOCKED"
    assert payload["remediation"]


@pytest.mark.req("NFR-12")
def test_worker_refuses_a_home_without_the_database_schema(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["worker", "--home", str(tmp_path / "empty-home"), "--once"])
    assert code == int(ExitCode.INFRA_OR_CONFIG)
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "FAILED" and "bootstrap" in payload["remediation"]


@pytest.mark.req("NFR-12")
def test_worker_once_drains_and_prints_a_json_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    asyncio.run(bootstrap(Settings(home=home)))
    code = main(["worker", "--home", str(home), "--once", "--concurrency", "1"])
    out = capsys.readouterr().out
    assert code == int(ExitCode.OK), out
    payload = json.loads(out)
    assert payload["status"] == "OK" and payload["runs"] == [] and payload["messages_dead"] == 0


@pytest.mark.req("FR-29")
def test_replay_of_a_missing_capsule_is_a_json_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["replay", str(tmp_path / "missing.bcz"), "--json", "--home", str(tmp_path / "home")])
    payload = json.loads(capsys.readouterr().out)
    assert code != int(ExitCode.OK) and code != int(ExitCode.DEFECT_REPRODUCED)
    assert payload["status"] in ("FAILED", "POLICY_DENIED")


@pytest.mark.req("FR-30")
def test_verify_fix_requires_a_source(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["verify-fix", "capsule.bcz", "--json"])
    assert raised.value.code == 2
    assert "--source" in capsys.readouterr().err
