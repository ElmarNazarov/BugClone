# SPDX-License-Identifier: Apache-2.0
"""The stage 22 gate procedure (scripts/native/stage22_gate.py) against an in-memory device (FT-14, FT-16)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.models.platform import DeviceProfile

from .test_devices_oracle_plan import ScreenAdapter

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / "scripts" / "native" / "stage22_gate.py"
ORACLE = REPO_ROOT / "examples" / "native-defect" / "oracle.json"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("stage22_gate", GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["stage22_gate"] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop("stage22_gate", None)


def builds(gate: ModuleType, tmp_path: Path) -> tuple[object, object]:
    profile = DeviceProfile(
        profile_id="native-defect-android",
        platform="android",
        os_version="34",
        app_identifier="com.example.bugclone.warehouse",
        automation_driver="uiautomator2",
        reset_policy="wipe_data",
    )
    out = []
    for name in ("defect", "fixed"):
        apk = tmp_path / f"{name}.apk"
        apk.write_bytes(f"synthetic {name} build".encode())
        out.append(gate.Build(name, profile, apk, gate.content_digest(apk)))
    return out[0], out[1]


@pytest.mark.req("FP-18", "FT-14", "FR-25")
async def test_gate_verifies_the_known_defect_and_rejects_the_fixed_build(gate: ModuleType, tmp_path: Path) -> None:
    spec = OracleSpec.model_validate_json(ORACLE.read_text(encoding="utf-8"))
    adapter = ScreenAdapter(tmp_path)
    defect, fixed = builds(gate, tmp_path)
    report = await gate.run_gate(adapter, defect, fixed, spec)

    assert report["status"] == "PASSED", report
    known, negative = report["scenarios"]
    assert known["verdict"] == "VERIFIED_REPRODUCTION"
    assert known["matched_replays"] == 3 and known["negative_control"] == "PASS"
    assert [r["outcome"] for r in known["runs"]] == ["MATCHED_FAILURE"] * 4 + ["PASS"]
    assert known["runs"][0]["observed_texts"] == ["Shipped: 2"]
    assert {r["observed_signature_id"] for r in known["runs"][1:4]} == {known["reference_signature_id"]}
    assert negative["verdict"] == "NO_REPRODUCTION" and negative["reference_signature_id"] is None
    assert [r["outcome"] for r in negative["runs"]] == ["PASS"] * 5
    assert adapter.sessions == 4 and adapter.resets == 6  # a fresh session per build, reset before each replay


@pytest.mark.req("FP-18", "FT-14", "FR-25")
async def test_gate_fails_when_the_defect_does_not_reproduce(gate: ModuleType, tmp_path: Path) -> None:
    """If the 'defect' build behaves correctly the gate must not report a reproduction (no simulated success)."""
    spec = OracleSpec.model_validate_json(ORACLE.read_text(encoding="utf-8"))
    adapter = ScreenAdapter(tmp_path)
    defect, fixed = builds(gate, tmp_path)
    same = gate.Build("defect", defect.profile, fixed.artifact, defect.candidate_hash)
    report = await gate.run_gate(adapter, same, fixed, spec)
    assert report["status"] == "FAILED"
    assert report["scenarios"][0]["verdict"] == "NO_REPRODUCTION"


@pytest.mark.req("FP-18", "FT-14", "T-11")
async def test_a_failed_device_reset_is_an_infrastructure_outcome_not_a_match(gate: ModuleType, tmp_path: Path) -> None:
    from bugclone_devices.base import ActionFailed

    spec = OracleSpec.model_validate_json(ORACLE.read_text(encoding="utf-8"))
    adapter = ScreenAdapter(tmp_path)
    original = adapter.reset
    calls = {"n": 0}

    async def flaky_reset(session: object) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ActionFailed("wipe_failed", "cmd: Failure calling service package: Broken pipe (32)")
        await original(session)  # type: ignore[arg-type]

    adapter.reset = flaky_reset  # type: ignore[method-assign]
    defect, fixed = builds(gate, tmp_path)
    report = await gate.run_gate(adapter, defect, fixed, spec)
    known = report["scenarios"][0]
    assert [r["outcome"] for r in known["runs"]] == [
        "MATCHED_FAILURE",
        "MATCHED_FAILURE",
        "INFRA_ERROR",
        "MATCHED_FAILURE",
        "PASS",
    ]
    assert known["verdict"] == "CANDIDATE" and report["status"] == "FAILED"
