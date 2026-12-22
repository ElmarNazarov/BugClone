# SPDX-License-Identifier: Apache-2.0
"""The iOS part of the stage 22 gate harness (``scripts/dev/native_gate.py ios``) without a simulator.

Receipts are built from synthetic XCUITest results; the verdicts come from the real oracle and
verification gate. The real run happens on a GitHub macOS runner (.github/workflows/native-ios-windows.yml).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from bugclone_devices.ios import XcuitestResult


def _load_gate() -> ModuleType:
    """``scripts/dev/native_gate.py`` is a script, not a package: load it by path."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "dev" / "native_gate.py"
    spec = importlib.util.spec_from_file_location("bugclone_native_gate", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


gate = _load_gate()


def _attempt(variant: str, index: int, total: str | None, *, candidate: str = "sha256:app") -> Any:
    observations = {"cartTotal": total} if total is not None else {}
    result = XcuitestResult(exit_code=0, succeeded=True, observations=observations)
    began = datetime(2026, 12, 22, 10, 0, tzinfo=UTC) + timedelta(minutes=index)
    receipt = gate.command_receipt(
        result.to_command_observation(gate.IOS_COMMAND),
        candidate_hash=candidate,
        runtime_id="6F2A1C3B-1D2E-4F5A-9B8C-7D6E5F4A3B2C",
        started_at=began,
        finished_at=began + timedelta(seconds=30),
    )
    return gate.Attempt(variant, index, receipt, 30.0)


def _variant(variant: str, totals: list[str | None]) -> list[Any]:
    return [_attempt(variant, i, t, candidate=f"sha256:{variant}") for i, t in enumerate(totals)]


@pytest.mark.req("FP-19", "FT-15", "FR-25")
def test_defect_build_is_verified_and_the_fixed_build_is_not() -> None:
    cases = gate.gate_cases(gate.ios_oracle(), _variant("defect", ["81.00"] * 4), _variant("fixed", ["90.00"] * 4))
    known, negative = cases["known-defect"], cases["negative-control"]
    assert known["verdict"] == "VERIFIED_REPRODUCTION" and known["met"]
    assert known["matched_replays"] == 3 and known["negative_control_status"] == "PASS"
    assert known["baseline"]["outcome"] == "MATCHED_FAILURE" and known["reference_signature_id"]
    assert negative["verdict"] == "NO_REPRODUCTION" and negative["met"]
    assert negative["reference_signature_id"] is None


@pytest.mark.req("FP-19", "FT-15", "FR-25")
def test_missing_or_disagreeing_observations_never_verify() -> None:
    fixed = _variant("fixed", ["90.00"] * 4)
    not_run = gate.gate_cases(gate.ios_oracle(), _variant("defect", [None] * 4), fixed)["known-defect"]
    assert not_run["verdict"] != "VERIFIED_REPRODUCTION" and not not_run["met"]
    flaky = gate.gate_cases(gate.ios_oracle(), _variant("defect", ["81.00", "81.00", "90.00", "81.00"]), fixed)
    assert flaky["known-defect"]["verdict"] == "FLAKY" and not flaky["known-defect"]["met"]
    broken_fix = gate.gate_cases(gate.ios_oracle(), _variant("defect", ["81.00"] * 4), _variant("fixed", ["81.00"] * 4))
    assert broken_fix["known-defect"]["verdict"] == "CANDIDATE"  # the negative control failed
    assert not broken_fix["negative-control"]["met"]
    with pytest.raises(ValueError):
        gate.gate_cases(gate.ios_oracle(), _variant("defect", ["81.00"]), fixed)


@pytest.mark.req("FP-19", "FR-25")
async def test_infrastructure_attempts_are_retried_like_the_orchestrator_and_never_judged() -> None:
    def infra(index: int) -> Any:
        attempt = _attempt("defect", index, None)
        attempt.receipt = attempt.receipt.model_copy(
            update={"infra": attempt.receipt.infra.model_copy(update={"runner_ok": False, "errors": ["lost"]})}
        )
        return attempt

    script = iter([infra(1), _attempt("defect", 1, "81.00")])
    tries: list[int] = []

    async def once(retry: int) -> Any:
        tries.append(retry)
        return next(script)

    final, discarded = await gate.with_infra_retries(once)
    assert tries == [0, 1] and len(discarded) == 1
    assert final.receipt.infra.runner_ok and final.receipt.commands[0].json_body["observations"]["cartTotal"] == "81.00"

    async def always(retry: int) -> Any:
        return infra(retry)

    final, discarded = await gate.with_infra_retries(always)
    assert gate.INFRA_RETRIES == 2 and len(discarded) == gate.INFRA_RETRIES
    assert not final.receipt.infra.runner_ok  # retries exhausted: the infrastructure outcome stays, never a PASS
    defect = [_attempt("defect", 0, "81.00"), final, *_variant("defect", ["81.00"] * 2)]
    case = gate.gate_cases(gate.ios_oracle(), defect, _variant("fixed", ["90.00"] * 4))["known-defect"]
    assert case["verdict"] != "VERIFIED_REPRODUCTION" and not case["met"]


@pytest.mark.req("FP-19")
async def test_latest_available_ios_runtime_is_selected() -> None:
    data = {
        "runtimes": [
            {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-17-5", "version": "17.5", "isAvailable": True},
            {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-18-2", "version": "18.2", "isAvailable": True},
            {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0", "version": "26.0", "isAvailable": False},
            {"identifier": "com.apple.CoreSimulator.SimRuntime.watchOS-11-0", "version": "11.0", "isAvailable": True},
        ]
    }

    async def run(argv: list[str]) -> str:
        assert argv == ["xcrun", "simctl", "list", "runtimes", "--json"]
        return json.dumps(data)

    async def broken(argv: list[str]) -> str:
        return "not json"

    assert await gate.latest_ios_runtime(run) == "18.2"
    assert await gate.latest_ios_runtime(broken) is None


@pytest.mark.req("FP-19", "FT-15")
@pytest.mark.skipif(sys.platform == "darwin", reason="checks the honest BLOCKED result on non-macOS hosts")
async def test_ios_gate_is_blocked_with_a_report_on_a_non_macos_host(tmp_path: Path) -> None:
    out = tmp_path / "ios.json"
    args = argparse.Namespace(
        out=out,
        os_version="auto",
        device_type="iPhone 15",
        work_dir=tmp_path / "work",
        defect_app=tmp_path / "missing-defect.app",
        defect_xctestrun=tmp_path / "missing.xctestrun",
        fixed_app=tmp_path / "missing-fixed.app",
        fixed_xctestrun=tmp_path / "missing.xctestrun",
        test_timeout=60.0,
    )
    assert await gate.run_ios(args) == gate.EXIT_BLOCKED
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["status"] == "BLOCKED" and report["blocked"][0]["component"] == "ios-host"
    assert "macOS" in report["blocked"][0]["remediation"] and "cases" not in report
