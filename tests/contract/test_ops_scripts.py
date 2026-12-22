# SPDX-License-Identifier: Apache-2.0
"""Stage 28 operational-target scripts (Master §19.7, FP-27): verdicts and the summary table.

``scripts/dev/ops_targets.py`` and ``scripts/dev/ops_summary.py`` are exercised on recorded report
shapes; the measurements themselves run in ``.github/workflows/ops-targets.yml``.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def ops(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "dev"))
    yield importlib.import_module("ops_targets")


@pytest.fixture
def summary(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "dev"))
    yield importlib.import_module("ops_summary")


def _lease_result(**overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "killed": {"worker": "w-a", "status": "SEARCHING"},
        "recovery_s": 61.2,
        "final_status": "COMPLETED",
        "final_verdict": "VERIFIED_REPRODUCTION",
        "expected_verdict": "VERIFIED_REPRODUCTION",
        "verified_runs_for_case": 1,
        "duplicate_oracle_keys": 0,
    }
    result.update(overrides)
    return result


@pytest.mark.req("FP-27", "NFR-12")
def test_lease_verdict_needs_recovery_within_five_minutes_and_one_verified_result(ops: ModuleType) -> None:
    assert ops.LEASE_TARGET_S == 300.0
    assert ops.lease_verdict(_lease_result())[0] == "PASS"
    assert ops.lease_verdict(_lease_result(recovery_s=300.5)) == ("FAIL", "recovery 300.5 s > 300 s")
    failed = ops.lease_verdict(_lease_result(final_status="FAILED", final_verdict="NOT_EVALUATED"))
    assert failed[0] == "FAIL" and "run ended FAILED" in failed[1]
    assert ops.lease_verdict(_lease_result(verified_runs_for_case=2))[1] == "duplicate verified result"
    assert ops.lease_verdict(_lease_result(duplicate_oracle_keys=1))[1] == "duplicate verified result"
    assert ops.lease_verdict(_lease_result(recovery_s=None))[0] == "FAIL"
    assert "no worker was killed" in ops.lease_verdict(_lease_result(killed=None))[1]


@pytest.mark.req("FP-27")
def test_ids_reach_sql_only_in_uuid_form_and_the_timeline_keeps_changes(ops: ModuleType) -> None:
    assert ops._sql_id("01a29d22-613b-70c1-8b9e-0ed1658142c9") == "01a29d22-613b-70c1-8b9e-0ed1658142c9"
    for bad in ("", "x' or '1'='1", "01a2;drop"):
        with pytest.raises(RuntimeError):
            ops._sql_id(bad)
    timeline = ops.Timeline()
    row = ops.RunRow("r", "SEARCHING", "w-a", "c", "", "1")
    timeline.observe(1.0, row)
    timeline.observe(1.5, row)
    timeline.observe(2.0, ops.RunRow("r", "SEARCHING", "w-b", "c", "", "1"))
    assert [(e["t_s"], e["lease_owner"]) for e in timeline.events] == [(1.0, "w-a"), (2.0, "w-b")]
    args = ops._parser().parse_args(["lease-recovery", "--kill-stages", "searching, verifying"])
    assert args.kill_stages == ("SEARCHING", "VERIFYING")


@pytest.mark.req("FP-27", "FT-22")
def test_summary_reports_measured_numbers_and_marks_what_was_not_measured(summary: ModuleType, tmp_path: Path) -> None:
    empty = summary.rows(tmp_path)
    assert [r["measured"] for r in empty] == ["not measured"] * 3
    latency_profile = {
        "profile": "interactive",
        "role": "acceptance",
        "status": "PASS",
        "throughput_rps": 210.5,
        "error_rate": 0.0,
        "overall": {"p50_ms": 120.0, "p95_ms": 310.0, "p99_ms": 400.0},
        "endpoints": {"a": {"p95_ms": 300.0}, "b": {"p95_ms": 330.0}},
    }
    capacity_profile = dict(latency_profile, profile="saturation", role="capacity", status="FAIL")
    (tmp_path / "lat").mkdir()
    (tmp_path / "lat" / "ops-api-latency.json").write_text(
        json.dumps({"results": {"profiles": [latency_profile, capacity_profile]}}), encoding="utf-8"
    )
    (tmp_path / "lease-recovery.json").write_text(
        json.dumps({"verdict": "PASS", "result": _lease_result(heartbeat_unhealthy_s=46.0)}), encoding="utf-8"
    )
    (tmp_path / "restore.json").write_text(
        json.dumps({"rto_seconds_restore_to_verified_service": 3.0, "rpo_seconds_last_write_to_snapshot": 0.3}),
        encoding="utf-8",
    )
    table = summary.rows(tmp_path)
    assert table[0]["verdict"] == "PASS" and "p95 310.0" in table[0]["measured"] and "330.0" in table[0]["measured"]
    assert table[1]["verdict"] == "capacity only, not gated (FAIL vs 500 ms)", "a capacity miss stays visible"
    table = table[:1] + table[2:]
    assert table[1]["verdict"] == "PASS" and "after 61.2 s" in table[1]["measured"]
    assert table[2] == {
        "target": "recovery drill RTO <= 2 h",
        "measured": "3.0 s restore start to verified service on a separate runner",
        "verdict": "PASS",
    }
    assert table[3]["verdict"].startswith("NOT MEASURED"), "the snapshot gap is not the RPO of a backup schedule"
    assert summary.markdown(table).startswith("## Stage 28 operational targets")
