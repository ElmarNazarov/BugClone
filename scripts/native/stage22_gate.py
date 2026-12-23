# SPDX-License-Identifier: Apache-2.0
"""Stage 22 gate run for the native adapters (FP-18, FP-20, FT-14, FT-16; Master stage 22, §19.7).

Runs the synthetic known defect of ``examples/native-defect`` through the real product path - device adapter
(``bugclone_devices``), plan bridge (``bugclone_devices.oracle_plan``), deterministic oracle
(``bugclone_oracle.DefaultOracleEvaluator``) and verification gate (``aggregate_verification``) - in two
scenarios:

* ``known_defect``: the defect build is the case; one baseline run freezes the reference signature, three
  independent replays (app data reset between them) are compared with it and the fixed build is the negative
  control. Expected verdict: ``VERIFIED_REPRODUCTION``.
* ``negative_control``: the fixed build is the case (same oracle, same procedure). Expected verdict:
  ``NO_REPRODUCTION`` - a correct build must never be reported as reproduced.

The script records every run (outcome, signature id, notes, durations), the preflight capability reports, tool
versions and the cleanup state in a JSON report and exits 0 only when both scenarios end with the expected
verdict and every session was cleaned up. It decides nothing itself: verdicts come from the gate.

Usage::

    python scripts/native/stage22_gate.py android --defect defect.apk --fixed fixed.apk \\
        --image "system-images;android-34;default;x86_64" --out report.json
    python scripts/native/stage22_gate.py electron --defect app-defect/ --fixed app-fixed/ --out report.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform as host_platform
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_devices.android import AndroidEmulatorAdapter
from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.electron import ElectronAdapter
from bugclone_devices.models import DeviceConfig, DeviceSession, DeviceUnavailable
from bugclone_devices.oracle_plan import run_plan
from bugclone_domain.enums import OracleOutcome, Verdict
from bugclone_domain.models.common import utcnow
from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus, OracleResult, OracleSpec, ReferenceSignature
from bugclone_domain.models.platform import DeviceProfile
from bugclone_oracle.evaluator import DefaultOracleEvaluator
from bugclone_oracle.signature import reference_from_result
from bugclone_oracle.verification import aggregate_verification

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ORACLE = REPO_ROOT / "examples" / "native-defect" / "oracle.json"
APP_ID = "com.example.bugclone.warehouse"
EXPECTED = {"known_defect": Verdict.VERIFIED_REPRODUCTION, "negative_control": Verdict.NO_REPRODUCTION}


@dataclass(frozen=True)
class Build:
    """One variant of the app: the profile that runs it, the artifact to install and its content hash."""

    name: str
    profile: DeviceProfile
    artifact: Path | None
    candidate_hash: str


def content_digest(path: Path) -> str:
    """sha256 of a file, or of a directory's files (relative path + bytes) without ``node_modules``."""
    digest = hashlib.sha256()
    if path.is_file():
        digest.update(path.read_bytes())
        return digest.hexdigest()
    for item in sorted(p for p in path.rglob("*") if p.is_file() and "node_modules" not in p.parts):
        digest.update(item.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        digest.update(item.read_bytes())
    return digest.hexdigest()


def _signature_id(result: OracleResult) -> str | None:
    return result.observed_signature.signature_id() if result.observed_signature is not None else None


async def _stop_and_check(adapter: DeviceAdapter, session: DeviceSession) -> dict[str, Any]:
    """Stop the session and report whether every per-session resource is gone (no residual app data)."""
    paths = [Path(session.resources[k]) for k in ("avd_home", "user_data_dir") if session.resources.get(k)]
    await adapter.stop(session)
    leftovers = [p.name for p in paths if p.exists()]
    return {"session_id": session.session_id, "checked": [p.name for p in paths], "leftovers": leftovers}


async def run_scenario(
    name: str,
    adapter: DeviceAdapter,
    case: Build,
    control: Build,
    spec: OracleSpec,
    *,
    replays: int = 3,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Baseline, ``replays`` independent replays and the negative control, judged by the oracle and the gate."""
    evaluator = DefaultOracleEvaluator()
    runs: list[dict[str, Any]] = []
    cleanup: list[dict[str, Any]] = []
    scenario_started = clock()

    async def one_run(
        session: DeviceSession,
        build: Build,
        kind: str,
        index: int,
        reference: ReferenceSignature | None,
        prepare: Callable[[], Awaitable[None]] | None = None,
    ) -> OracleResult:
        started = clock()
        run_id = f"{name}-{kind}-{index}"
        try:
            if prepare is not None:
                await prepare()
        except ActionFailed as exc:
            # The device could not be reset: an infrastructure outcome for the oracle, never a match.
            now = utcnow()
            receipt = ExecutionReceipt(
                receipt_id=f"receipt-{run_id}",
                run_id=run_id,
                runtime_id=f"{adapter.platform}:{session.session_id}",
                candidate_hash=build.candidate_hash,
                started_at=now,
                finished_at=now,
                infra=InfraStatus(runner_ok=False, errors=[f"reset failed: {exc.code}: {exc.detail[:200]}"]),
            )
        else:
            receipt = await run_plan(adapter, session, spec, run_id=run_id, candidate_hash=build.candidate_hash)
        result = evaluator.evaluate_sync(
            spec, receipt, reference, run_index=index, is_negative_control=kind == "negative_control"
        )
        runs.append(
            {
                "run_id": run_id,
                "kind": kind,
                "build": build.name,
                "run_index": index,
                "outcome": result.outcome.value,
                "observed_signature_id": _signature_id(result),
                "reference_signature_id": result.reference_signature_id,
                "observed_texts": [u.text for u in receipt.ui if u.phase == "observe"],
                "reached_actions": f"{receipt.reached_actions}/{receipt.total_actions}",
                "ui_steps": [
                    {"step": f"{u.phase}[{u.action_index}].steps[{u.step_index}]", "action": u.action, "ok": u.ok}
                    | ({"error": u.error} if u.error else {})
                    for u in receipt.ui
                ],
                "infra_errors": list(receipt.infra.errors),
                "notes": list(result.notes),
                "duration_s": round(clock() - started, 3),
            }
        )
        return result

    session = await adapter.start(case.profile, case.artifact)
    replay_results: list[OracleResult] = []
    reference: ReferenceSignature | None = None
    try:
        baseline = await one_run(session, case, "baseline", 0, None)
        if baseline.outcome == OracleOutcome.MATCHED_FAILURE:
            reference = reference_from_result(baseline, run_id=f"{name}-baseline-0", provenance="baseline")
        for index in range(1, replays + 1):
            replay = await one_run(session, case, "replay", index, reference, prepare=lambda: adapter.reset(session))
            replay_results.append(replay)
    finally:
        cleanup.append(await _stop_and_check(adapter, session))

    control_session = await adapter.start(control.profile, control.artifact)
    try:
        negative = await one_run(control_session, control, "negative_control", replays + 1, reference)
    finally:
        cleanup.append(await _stop_and_check(adapter, control_session))

    summary = aggregate_verification(
        replay_results,
        negative,
        required=replays,
        has_reference=reference is not None,
        symptom_only=spec.symptom_only,
    )
    expected = EXPECTED.get(name)
    return {
        "scenario": name,
        "case_build": case.name,
        "control_build": control.name,
        "reference_signature_id": reference.signature_id if reference is not None else None,
        "verdict": summary.verdict.value,
        "expected_verdict": expected.value if expected is not None else None,
        "as_expected": expected is not None and summary.verdict == expected,
        "matched_replays": summary.matched_replays,
        "total_replays": summary.total_replays,
        "negative_control": summary.negative_control,
        "reasons": list(summary.reasons),
        "runs": runs,
        "cleanup": cleanup,
        "cleanup_ok": all(not c["leftovers"] for c in cleanup),
        "duration_s": round(clock() - scenario_started, 3),
    }


async def run_gate(
    adapter: DeviceAdapter, defect: Build, fixed: Build, spec: OracleSpec, *, replays: int = 3
) -> dict[str, Any]:
    """Preflight, then both scenarios. A blocked host yields a BLOCKED report, never a simulated success."""
    reports = await adapter.preflight(defect.profile)
    report: dict[str, Any] = {
        "schema": "bugclone.stage22-native-gate.v1",
        "platform": adapter.platform,
        "oracle_id": spec.oracle_id,
        "oracle_spec_hash": spec.spec_hash(),
        "builds": {b.name: {"candidate_hash": b.candidate_hash} for b in (defect, fixed)},
        "profile": defect.profile.model_dump(mode="json", exclude={"image_ref"}),
        "capability": [r.model_dump(mode="json") for r in reports],
        "scenarios": [],
    }
    try:
        for name, case, control in (("known_defect", defect, fixed), ("negative_control", fixed, fixed)):
            report["scenarios"].append(await run_scenario(name, adapter, case, control, spec, replays=replays))
    except DeviceUnavailable as exc:
        report["status"] = "BLOCKED"
        report["blocked"] = [r.model_dump(mode="json") for r in exc.reports]
        report["tool_versions"] = dict(adapter.tool_versions)
        return report
    except ActionFailed as exc:
        report["status"] = "ERROR"
        report["error"] = {"code": exc.code, "detail": exc.detail[:500]}
        report["tool_versions"] = dict(adapter.tool_versions)
        return report
    report["tool_versions"] = dict(adapter.tool_versions)
    ok = len(report["scenarios"]) == 2 and all(s["as_expected"] and s["cleanup_ok"] for s in report["scenarios"])
    report["status"] = "PASSED" if ok else "FAILED"
    return report


def _builds(args: argparse.Namespace) -> tuple[DeviceAdapter, Build, Build]:
    work = Path(args.work_dir or tempfile.mkdtemp(prefix="bc-native-"))
    if args.platform == "android":
        config = DeviceConfig(work_dir=work, boot_timeout_s=args.boot_timeout, install_timeout_s=600)
        adapter: DeviceAdapter = AndroidEmulatorAdapter(config)
        profile = DeviceProfile(
            profile_id="native-defect-android",
            platform="android",
            os_version=args.image.split(";")[1].removeprefix("android-"),
            image_ref=args.image,
            app_identifier=APP_ID,
            automation_driver="uiautomator2",
            locale="en-US",
            timezone="Etc/UTC",
            reset_policy="wipe_data",
        )
        builds = [
            Build(name, profile, Path(path).resolve(), content_digest(Path(path)))
            for name, path in (("defect", args.defect), ("fixed", args.fixed))
        ]
    else:
        adapter = ElectronAdapter(DeviceConfig(work_dir=work), driver_mode="cdp")
        builds = []
        for name, path in (("defect", args.defect), ("fixed", args.fixed)):
            app = Path(path).resolve()
            profile = DeviceProfile(
                profile_id=f"native-defect-electron-{name}",
                platform="electron",
                os_version=f"{host_platform.system()}-{host_platform.release()}"[:60],
                image_ref=str(app),
                app_identifier=APP_ID,
                automation_driver="playwright-electron",
                locale="en-US",
                timezone="Etc/UTC",
                viewport=(900, 600),
                reset_policy="wipe_data",
            )
            builds.append(Build(name, profile, None, content_digest(app)))
    return adapter, builds[0], builds[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("platform", choices=["android", "electron"])
    parser.add_argument("--defect", required=True, help="defect build: APK (android) or app directory (electron)")
    parser.add_argument("--fixed", required=True, help="fixed build: APK (android) or app directory (electron)")
    parser.add_argument("--image", default="system-images;android-34;default;x86_64", help="Android system image")
    parser.add_argument("--oracle", default=str(DEFAULT_ORACLE))
    parser.add_argument("--replays", type=int, default=3)
    parser.add_argument("--boot-timeout", type=float, default=900.0)
    parser.add_argument("--work-dir", default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    spec = OracleSpec.model_validate_json(Path(args.oracle).read_text(encoding="utf-8"))
    adapter, defect, fixed = _builds(args)
    started = time.monotonic()
    report = asyncio.run(run_gate(adapter, defect, fixed, spec, replays=args.replays))
    report["duration_s"] = round(time.monotonic() - started, 3)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for scenario in report["scenarios"]:
        print(
            f"{scenario['scenario']}: verdict={scenario['verdict']} expected={scenario['expected_verdict']} "
            f"replays={scenario['matched_replays']}/{scenario['total_replays']} "
            f"control={scenario['negative_control']} cleanup_ok={scenario['cleanup_ok']} "
            f"duration={scenario['duration_s']}s"
        )
    if "error" in report:
        print(f"error: {report['error']['code']}: {report['error']['detail']}")
    for blocked in report.get("blocked", []):
        print(f"blocked: {blocked['component']}: {blocked['detail']}")
    print(f"status={report['status']}")
    return 0 if report["status"] == "PASSED" else 1


if __name__ == "__main__":
    sys.exit(main())
