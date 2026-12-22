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
        "killed_worker_leftovers": {"containers": [], "networks": [], "volumes": []},
        "orphans_removed_after_kill_s": 64.0,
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


@pytest.mark.req("FP-27", "NFR-13", "FT-21")
def test_lease_verdict_fails_when_the_killed_workers_sandboxes_are_left_behind(ops: ModuleType) -> None:
    passed = ops.lease_verdict(_lease_result())
    assert passed[0] == "PASS" and "removed 64.0 s after the kill" in passed[1]
    left = {"containers": ["2f1df3fefea6", "0db75d75710d"], "networks": ["23b39b089172"], "volumes": []}
    verdict, reason = ops.lease_verdict(_lease_result(killed_worker_leftovers=left))
    assert verdict == "FAIL"
    assert reason == "orphaned sandboxes of the killed worker were not removed: 2 containers, 1 networks"
    unchecked = ops.lease_verdict(_lease_result(killed_worker_leftovers=None))
    assert unchecked == ("FAIL", "the killed worker's leftover sandboxes were not checked")


@pytest.mark.req("FP-27", "NFR-13")
def test_orphan_wait_polls_until_the_resources_are_gone_or_the_timeout(ops: ModuleType) -> None:
    clock = {"t": 0.0}
    seen = [
        {"containers": ["a", "b"], "networks": ["n"], "volumes": ["v"]},
        {"containers": ["a"], "networks": [], "volumes": []},
        {"containers": [], "networks": [], "volumes": []},
    ]

    def probe() -> dict[str, list[str]]:
        return seen.pop(0) if len(seen) > 1 else seen[0]

    def sleep(seconds: float) -> None:
        clock["t"] += seconds

    first, last, waited = ops.wait_for_orphan_cleanup(probe, timeout_s=60, sleep=sleep, clock=lambda: clock["t"])
    assert first["containers"] == ["a", "b"] and not any(last.values()) and waited == 4.0
    stuck = {"containers": ["a"], "networks": [], "volumes": []}
    _, last, waited = ops.wait_for_orphan_cleanup(
        lambda: stuck, timeout_s=10, sleep=sleep, clock=lambda: clock["t"] - 4.0
    )
    assert last == stuck and waited >= 10


def _writes(ops: ModuleType, start: float, count: int, every: float = 2.0) -> list[Any]:
    return [ops.Write(seq=i + 1, acked_at=start + i * every) for i in range(count)]


@pytest.mark.req("FP-27", "NFR-19", "FT-22")
def test_rpo_analysis_measures_the_data_loss_window_of_the_crash(ops: ModuleType) -> None:
    writes = _writes(ops, 1000.0, 200)  # one write every 2 s from t=1000 to t=1398
    snapshot = 1100.5  # the restored backup's snapshot started at t=1100.5: writes 1..51 are in it
    surviving = set(range(1, 52))
    rpo = ops.rpo_analysis(writes, surviving, crash_at=1399.0, snapshot_started_at=snapshot)
    assert rpo["writes_restored"] == 51 and rpo["writes_lost"] == 149
    assert rpo["data_loss_window_s"] == 299.0, "crash at 1399, last restored write acknowledged at 1100"
    assert rpo["crash_after_snapshot_s"] == 298.5
    assert rpo["restored_writes_are_a_prefix"] and rpo["lost_writes_acked_before_snapshot"] == []
    broken = ops.rpo_analysis(writes, surviving - {10}, crash_at=1399.0, snapshot_started_at=snapshot)
    assert not broken["restored_writes_are_a_prefix"]
    assert broken["lost_writes_acked_before_snapshot"] == [10]
    stale = ops.rpo_analysis(writes, set(range(1, 30)), crash_at=1399.0, snapshot_started_at=snapshot)
    assert stale["lost_writes_acked_before_snapshot"][:2] == [30, 31], "the snapshot must hold what came before it"


@pytest.mark.req("FP-27", "NFR-19", "FT-22")
def test_backup_verdict_needs_rto_rpo_and_a_consistent_restore(ops: ModuleType) -> None:
    assert ops.RPO_TARGET_S == 900.0 and ops.RTO_TARGET_S == 7200.0
    writes = _writes(ops, 1000.0, 200)
    good_rpo = ops.rpo_analysis(writes, set(range(1, 52)), crash_at=1399.0, snapshot_started_at=1100.0)
    good = {"rto_s": 42.0, "rpo": good_rpo, "profile_rpo_bound_s": 303.0}
    verdict, reason = ops.backup_verdict(good)
    assert verdict == "PASS" and "data-loss window 299.0 s" in reason and "149 of 200" in reason
    assert ops.backup_verdict(dict(good, rto_s=7300.0))[1] == "RTO 7300.0 s > 7200 s"
    late = dict(good, rpo=dict(good_rpo, data_loss_window_s=901.0))
    assert ops.backup_verdict(late)[1] == "data-loss window 901.0 s > 900 s"
    loose = ops.backup_verdict(dict(good, profile_rpo_bound_s=960.0))
    assert loose[0] == "FAIL" and "worst case" in loose[1], "a 15-minute interval cannot promise a 15-minute RPO"
    torn = dict(good, rpo=dict(good_rpo, restored_writes_are_a_prefix=False))
    assert "consistent prefix" in ops.backup_verdict(torn)[1]
    assert ops.backup_verdict({})[0] == "FAIL"
    args = ops._parser().parse_args(["backup-drill"])
    assert args.interval == 300 and args.min_backups == 2 and args.crash_margin == 20.0


@pytest.mark.req("FP-27")
def test_worker_ids_reach_sql_only_in_plain_form(ops: ModuleType) -> None:
    assert ops._sql_name("bctest-ops-1a2b3c4d-a") == "bctest-ops-1a2b3c4d-a"
    for bad in ("", "w'; drop table runs; --", "w a", "ш"):
        with pytest.raises(RuntimeError):
            ops._sql_name(bad)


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
    assert [r["measured"] for r in empty] == ["not measured"] * 4
    latency_profile = {
        "profile": "saturation",
        "role": "acceptance",
        "status": "PASS",
        "throughput_rps": 210.5,
        "error_rate": 0.0,
        "overall": {"p50_ms": 120.0, "p95_ms": 310.0, "p99_ms": 400.0},
        "endpoints": {"a": {"p95_ms": 300.0}, "b": {"p95_ms": 330.0}},
    }
    capacity_profile = dict(latency_profile, profile="interactive", role="informational", status="FAIL")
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
    assert table[1]["verdict"] == "informational, not gated (FAIL vs 500 ms)", "a paced miss stays visible"
    table = table[:1] + table[2:]
    assert table[1]["verdict"] == "PASS" and "after 61.2 s" in table[1]["measured"]
    assert "sandboxes removed 64.0 s after the kill" in table[1]["measured"]
    assert table[2] == {
        "target": "recovery drill RTO <= 2 h (NFR-19 drill)",
        "measured": "3.0 s restore start to verified service on a separate runner",
        "verdict": "PASS",
    }
    assert table[3]["measured"] == "not measured", "no backup-profile drill report: nothing is filled in"
    (tmp_path / "backup-drill.json").write_text(
        json.dumps(
            {
                "verdict": "PASS",
                "interval_s": 300,
                "result": {
                    "rto_s": 41.5,
                    "profile_rpo_bound_s": 302.0,
                    "rpo": {"crash_after_snapshot_s": 280.1, "data_loss_window_s": 281.9, "writes_lost": 140,
                            "writes_acknowledged": 450},
                },
            }
        ),
        encoding="utf-8",
    )  # fmt: skip
    profile_row = summary.rows(tmp_path)[-1]
    assert profile_row["verdict"] == "PASS"
    assert "data-loss window 281.9 s" in profile_row["measured"] and "RTO 41.5 s" in profile_row["measured"]
    assert summary.markdown(table).startswith("## Stage 28 operational targets")
