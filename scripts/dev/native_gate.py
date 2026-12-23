# SPDX-License-Identifier: Apache-2.0
"""Stage 22 gate runs on real hosts (Master stage 22, §19.7; FP-19, FR-25, FR-28).

``python scripts/dev/native_gate.py ios ...`` drives the iOS Simulator through
``bugclone_devices.ios.IosSimulatorAdapter`` (simctl create/boot/install, ``xcodebuild
test-without-building``, erase between attempts, delete) with two builds of the synthetic app in
``adapters/devices/testdata/ios-cart``: the defect build and the fixed build.

``python scripts/dev/native_gate.py windows-msvc ...`` runs the native Windows/MSVC profile: the
Rust engine built for ``x86_64-pc-windows-msvc`` validates a synthetic dataset produced by a known
defect (an order deleted without its items) and the dataset of the fixed code path, through
``bugclone_engine.EngineClient`` in native mode; every result is cross-checked with the Python
reference.

Both commands turn every attempt into an ``ExecutionReceipt`` and leave the verdict to the product's
deterministic path: ``DefaultOracleEvaluator`` (first defect attempt against the declared reference
failure, frozen as the baseline reference), three independent replays, the negative control, and
``aggregate_verification``. Two cases are reported:

* ``known-defect``: replays on the defect build, the fixed build as negative control; expected
  ``VERIFIED_REPRODUCTION``;
* ``negative-control``: the same oracle against the fixed build only; expected
  ``NO_REPRODUCTION`` (not verified, and every replay was evaluable and passed).

Exit codes: 0 both expectations met, 1 an expectation failed, 2 BLOCKED (a host capability is
missing; the report says which, with remediation). All data is synthetic; the report never contains
raw tool output beyond bounded excerpts of tool versions and the last lines of the xcodebuild log.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bugclone_domain.enums import OracleOutcome, SupportLevel, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import CommandObservation, ExecutionReceipt, InfraStatus, OracleSpec
from bugclone_oracle.evaluator import DefaultOracleEvaluator
from bugclone_oracle.signature import reference_from_result
from bugclone_oracle.verification import aggregate_verification

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2
REPLAYS = 3
# An attempt that ends in an infrastructure outcome is run again, never judged: the same number of
# retries as the orchestrator's default (``OrchestratorConfig.infra_retries``).
INFRA_RETRIES = 2
ATTEMPTS_PER_VARIANT = REPLAYS + 1  # defect: baseline + replays; fixed: negative control + replays

IOS_COMMAND = "xcuitest"
IOS_BUNDLE_ID = "test.bugclone.cart"
IOS_EXPECTED_TOTAL = "90.00"
ENGINE_COMMAND = "engine-validate"
MSVC_TRIPLE = "x86_64-pc-windows-msvc"


# ----------------------------------------------------------------------------------------- model
@dataclass
class Attempt:
    """One execution of the scenario on one build/dataset variant."""

    variant: str  # "defect" | "fixed"
    index: int
    receipt: ExecutionReceipt
    duration_s: float
    details: dict[str, Any] = field(default_factory=dict)


def command_receipt(
    observation: CommandObservation,
    *,
    candidate_hash: str,
    runtime_id: str,
    started_at: datetime,
    finished_at: datetime,
    errors: Sequence[str] = (),
) -> ExecutionReceipt:
    """A receipt of a scenario with one approved command action (the target action)."""
    return ExecutionReceipt(
        receipt_id=new_id(),
        run_id=new_id(),
        runtime_id=runtime_id,
        candidate_hash=candidate_hash,
        started_at=started_at,
        finished_at=finished_at,
        infra=InfraStatus(runner_ok=not errors, errors=list(errors)),
        commands=[observation],
        reached_actions=1,
        total_actions=1,
    )


async def with_infra_retries(
    run_once: Callable[[int], Awaitable[Attempt]], retries: int = INFRA_RETRIES
) -> tuple[Attempt, list[Attempt]]:
    """One logical attempt; infrastructure outcomes are retried up to ``retries`` times.

    Returns the attempt that is judged (the first clean one, or the last infrastructure one when the
    retries are exhausted, which the oracle then classifies as ``INFRA_ERROR``) and the discarded ones.
    """
    discarded: list[Attempt] = []
    for retry in range(retries + 1):
        attempt = await run_once(retry)
        if attempt.receipt.infra.runner_ok and not attempt.receipt.infra.errors:
            return attempt, discarded
        discarded.append(attempt)
    return discarded.pop(), discarded


def _attempt_ref(attempt: Attempt) -> str:
    return f"{attempt.variant}#{attempt.index}"


def evaluate_case(
    spec: OracleSpec,
    *,
    baseline: Attempt,
    replays: Sequence[Attempt],
    control: Attempt | None,
) -> dict[str, Any]:
    """Oracle results and the verification verdict of one case (product path, no judgement here)."""
    evaluator = DefaultOracleEvaluator()
    first = evaluator.evaluate_sync(spec, baseline.receipt, None, run_index=0)
    reference = None
    if first.outcome == OracleOutcome.MATCHED_FAILURE:
        reference = reference_from_result(first, run_id=baseline.receipt.run_id, provenance="baseline")
    results = [
        evaluator.evaluate_sync(spec, attempt.receipt, reference, run_index=i)
        for i, attempt in enumerate(replays, start=1)
    ]
    control_result = (
        evaluator.evaluate_sync(spec, control.receipt, reference, run_index=0, is_negative_control=True)
        if control is not None
        else None
    )
    summary = aggregate_verification(
        results,
        control_result,
        required=REPLAYS,
        has_reference=reference is not None,
        symptom_only=spec.symptom_only,
    )
    negative: dict[str, Any] | None = None
    if control is not None and control_result is not None:
        negative = {
            "attempt": _attempt_ref(control),
            "outcome": control_result.outcome.value,
            "notes": control_result.notes,
        }
    return {
        "baseline": {"attempt": _attempt_ref(baseline), "outcome": first.outcome.value, "notes": first.notes},
        "reference_signature_id": reference.signature_id if reference is not None else None,
        "replays": [
            {"attempt": _attempt_ref(a), "outcome": r.outcome.value, "notes": r.notes}
            for a, r in zip(replays, results, strict=True)
        ],
        "negative_control": negative,
        "verdict": summary.verdict.value,
        "matched_replays": summary.matched_replays,
        "total_replays": summary.total_replays,
        "negative_control_status": summary.negative_control,
        "reasons": summary.reasons,
    }


def gate_cases(spec: OracleSpec, defect: Sequence[Attempt], fixed: Sequence[Attempt]) -> dict[str, Any]:
    """The two stage-gate cases and whether each met its expectation."""
    if len(defect) < ATTEMPTS_PER_VARIANT or len(fixed) < ATTEMPTS_PER_VARIANT:
        raise ValueError(f"each variant needs {ATTEMPTS_PER_VARIANT} attempts")
    known = evaluate_case(spec, baseline=defect[0], replays=defect[1:], control=fixed[0])
    negative = evaluate_case(spec, baseline=fixed[0], replays=fixed[1:], control=None)
    verified = Verdict.VERIFIED_REPRODUCTION.value
    known["expected"] = verified
    known["met"] = known["verdict"] == verified
    # Not verified, and not merely short of evidence: every evaluable replay on the fixed build passed.
    negative["expected"] = Verdict.NO_REPRODUCTION.value
    negative["met"] = negative["verdict"] == Verdict.NO_REPRODUCTION.value
    return {"known-defect": known, "negative-control": negative}


def attempt_rows(attempts: Sequence[Attempt]) -> list[dict[str, Any]]:
    return [
        {
            "attempt": _attempt_ref(a),
            "duration_s": round(a.duration_s, 3),
            "started_at": a.receipt.started_at.isoformat(),
            "command": a.receipt.commands[0].model_dump(mode="json") if a.receipt.commands else None,
            "infra_errors": list(a.receipt.infra.errors),
            **a.details,
        }
        for a in attempts
    ]


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _tool_line(argv: Sequence[str], timeout: float = 60, max_lines: int = 4) -> str | None:
    """First lines of a version command (argv list, never a shell); ``None`` when it cannot run."""
    exe = shutil.which(argv[0])
    if exe is None:
        return None
    try:
        proc = subprocess.run([exe, *argv[1:]], capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
    return "\n".join(text.splitlines()[:max_lines])[:800]


def _host_facts() -> dict[str, Any]:
    return {
        "date_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": sys.platform,
        "machine": platform.machine(),
        "os": platform.platform(),
        "python": platform.python_version(),
    }


def finish(report: dict[str, Any], out: Path) -> int:
    """Write the report; PASS only when every case met its expectation (and nothing else failed)."""
    cases = report.get("cases") or {}
    met = bool(cases) and all(case["met"] for case in cases.values()) and not report.get("failures")
    report["status"] = "PASS" if met else "FAIL"
    write_report(out, report)
    for name, case in cases.items():
        state = "met" if case["met"] else "NOT met"
        print(f"{name}: verdict {case['verdict']} (expected {case['expected']}) -> {state}")
    for failure in report.get("failures", []):
        print(f"FAIL: {failure}")
    print(f"{report['gate']}: {report['status']} ({out})")
    return EXIT_OK if met else EXIT_FAILED


def blocked(report: dict[str, Any], out: Path, reasons: list[dict[str, Any]]) -> int:
    report["status"] = "BLOCKED"
    report["blocked"] = reasons
    write_report(out, report)
    for reason in reasons:
        print(f"BLOCKED: {reason.get('component')}: {reason.get('detail')} ({reason.get('remediation') or ''})")
    return EXIT_BLOCKED


def content_hash(path: Path) -> str:
    """Content hash of a build product (an .app directory or a file): the candidate identity."""
    digest = hashlib.sha256()
    if path.is_file():
        digest.update(path.read_bytes())
    else:
        for file in sorted(p for p in path.rglob("*") if p.is_file()):
            digest.update(file.relative_to(path).as_posix().encode())
            digest.update(file.read_bytes())
    return "sha256:" + digest.hexdigest()


# ------------------------------------------------------------------------------------------ iOS
def ios_oracle() -> OracleSpec:
    """Approved oracle of the synthetic iOS case: one 10% discount on 100.00 must give 90.00."""
    return OracleSpec.model_validate(
        {
            "oracle_id": "ios-cart-discount-total",
            "description": "Synthetic iOS cart: the total after one 10% discount on 100.00 is 90.00",
            "commands": {
                IOS_COMMAND: {
                    "command_id": IOS_COMMAND,
                    "argv": ["xcodebuild", "test-without-building"],
                    "service": "ios-simulator",
                    "timeout_ms": 1_800_000,
                    "expects_json": True,
                }
            },
            "actions": [{"kind": "command", "command": IOS_COMMAND}],
            "expected": [
                {
                    "id": "rule-total",
                    "kind": "command_json",
                    "command": IOS_COMMAND,
                    "path": "$.observations.cartTotal",
                    "operator": "eq",
                    "value": IOS_EXPECTED_TOTAL,
                    "description": "cart total shown after one 10% discount",
                }
            ],
            "reference_failure": {
                "category": "invariant_violation",
                "predicate": "the cart total after one 10% discount differs from 90.00",
                "failed_check_ids": ["rule-total"],
                "operation_id": f"command:{IOS_COMMAND}",
            },
            "negative_control": {
                "fixture_ref": "generated:negative",
                "description": "the fixed build (BUGCLONE_FIXED) of the same app",
            },
            "repetitions": REPLAYS,
        }
    )


async def latest_ios_runtime(run: Callable[[list[str]], Awaitable[str]]) -> str | None:
    """Version of the newest *available* iOS simulator runtime (``simctl list runtimes --json``)."""
    try:
        data = json.loads(await run(["xcrun", "simctl", "list", "runtimes", "--json"]))
    except (json.JSONDecodeError, OSError):
        return None
    versions = []
    for rt in data.get("runtimes", []) if isinstance(data, dict) else []:
        if isinstance(rt, dict) and rt.get("isAvailable") and "SimRuntime.iOS" in str(rt.get("identifier", "")):
            parts = str(rt.get("version", "")).split(".")
            if all(p.isdigit() for p in parts):
                versions.append(tuple(int(p) for p in parts))
    return ".".join(str(p) for p in max(versions)) if versions else None


async def _capture(argv: list[str]) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
    return out.decode("utf-8", errors="replace")


async def run_ios(args: argparse.Namespace) -> int:
    from bugclone_devices.ios import IosSimulatorAdapter
    from bugclone_devices.models import DeviceConfig, overall_level
    from bugclone_domain.models.platform import DeviceProfile

    out: Path = args.out
    report: dict[str, Any] = {
        "gate": "stage-22-ios",
        "host": _host_facts(),
        "oracle": ios_oracle().model_dump(mode="json"),
    }
    started = time.monotonic()
    os_version = args.os_version
    if os_version == "auto":
        os_version = (await latest_ios_runtime(_capture) if sys.platform == "darwin" else None) or "17.5"
    profile = DeviceProfile(
        profile_id="bugclone-cart-ios",
        platform="ios",
        os_version=os_version,
        image_ref=args.device_type,
        architecture=platform.machine() or "arm64",
        app_identifier=IOS_BUNDLE_ID,
        automation_driver="xcuitest",
        locale="en-US",
        timezone="UTC",
        reset_policy="fresh_snapshot",
    )
    report["profile"] = profile.model_dump(mode="json")
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=args.work_dir, boot_timeout_s=900, install_timeout_s=600))
    capability = await adapter.preflight(profile)
    report["capability"] = [c.model_dump(mode="json") for c in capability]
    if overall_level(capability) not in (SupportLevel.SUPPORTED, SupportLevel.EXPERIMENTAL):
        bad = [
            c.model_dump(mode="json") for c in capability if c.level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED)
        ]
        return blocked(report, out, bad)
    variants = {"defect": (args.defect_app, args.defect_xctestrun), "fixed": (args.fixed_app, args.fixed_xctestrun)}
    attempts: dict[str, list[Attempt]] = {}
    infra_attempts: list[Attempt] = []
    for variant, (app, xctestrun) in variants.items():
        candidate = content_hash(app)
        session = await adapter.start(profile, app)
        rows: list[Attempt] = []
        try:
            for index in range(ATTEMPTS_PER_VARIANT):

                async def once(
                    retry: int,
                    variant: str = variant,
                    index: int = index,
                    session: Any = session,
                    xctestrun: Path = xctestrun,
                    candidate: str = candidate,
                ) -> Attempt:
                    t0 = time.monotonic()
                    if index or retry:
                        await adapter.reset(session)  # erase the simulator and reinstall: independent attempts
                    began = datetime.now(UTC)
                    result = await adapter.run_xcuitest(session, xctestrun, timeout_s=args.test_timeout)
                    finished = datetime.now(UTC)
                    receipt = command_receipt(
                        result.to_command_observation(IOS_COMMAND),
                        candidate_hash=candidate,
                        runtime_id=session.device_id,
                        started_at=began,
                        finished_at=finished,
                        errors=[result.infra_error] if result.infra_error else (),
                    )
                    details: dict[str, Any] = {
                        "infra_retry": retry,
                        "xcuitest_seconds": round((finished - began).total_seconds(), 3),
                        "xcodebuild_exit_code": result.exit_code,
                        "xcuitest_succeeded": result.succeeded,
                        "simulator_udid": session.device_id,
                    }
                    log = session.artifacts_dir / "xcodebuild.log"
                    if result.infra_error and log.is_file():
                        details["xcodebuild_log_tail"] = log.read_text(encoding="utf-8", errors="replace").splitlines()[
                            -15:
                        ]
                    print(
                        f"ios {variant}#{index} (try {retry + 1}): observations {result.observations} "
                        f"exit {result.exit_code}{' infra: ' + result.infra_error if result.infra_error else ''}",
                        flush=True,
                    )
                    return Attempt(variant, index, receipt, time.monotonic() - t0, details)

                judged, discarded = await with_infra_retries(once)
                rows.append(judged)
                infra_attempts.extend(discarded)
        finally:
            log = session.artifacts_dir / "xcodebuild.log"
            if log.is_file():
                tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
                report.setdefault("xcodebuild_log_tail", {})[variant] = tail
            await adapter.stop(session)
        attempts[variant] = rows
        report.setdefault("candidates", {})[variant] = candidate
    report["tool_versions"] = dict(adapter.tool_versions)
    report["attempts"] = attempt_rows([*attempts["defect"], *attempts["fixed"]])
    report["infra_attempts"] = attempt_rows(infra_attempts)  # retried, never judged
    report["cases"] = gate_cases(ios_oracle(), attempts["defect"], attempts["fixed"])
    report["duration_s"] = round(time.monotonic() - started, 1)
    return finish(report, out)


# ------------------------------------------------------------------------------- Windows / MSVC
def engine_oracle() -> OracleSpec:
    """Approved oracle of the synthetic data case: the order/item dataset must be structurally valid."""
    return OracleSpec.model_validate(
        {
            "oracle_id": "windows-engine-order-delete",
            "description": "Synthetic shop dataset after deleting an order: no item may reference a missing order",
            "commands": {
                ENGINE_COMMAND: {
                    "command_id": ENGINE_COMMAND,
                    "argv": ["bugclone-engine", "serve"],
                    "service": "engine",
                    "timeout_ms": 120_000,
                    "expects_json": True,
                }
            },
            "actions": [{"kind": "command", "command": ENGINE_COMMAND}],
            "expected": [
                {
                    "id": "rule-dataset-valid",
                    "kind": "command_json",
                    "command": ENGINE_COMMAND,
                    "path": "$.valid",
                    "operator": "eq",
                    "value": True,
                    "description": "graph.validate reports a structurally valid dataset",
                }
            ],
            "reference_failure": {
                "category": "invariant_violation",
                "predicate": "order_items keep a reference to a deleted order",
                "stable_markers": ["items_order_fk"],
                "failed_check_ids": ["rule-dataset-valid"],
                "operation_id": f"command:{ENGINE_COMMAND}",
            },
            "negative_control": {"fixture_ref": "generated:negative", "description": "dataset of the fixed delete"},
            "repetitions": REPLAYS,
        }
    )


def shop_datasets() -> dict[str, dict[str, Any]]:
    """Synthetic datasets after "delete order 12": the defect keeps its items, the fix deletes them too."""
    from bugclone_engine import golden

    defect = json.loads(json.dumps(golden.SHOP_FIXTURE))
    defect["tables"]["public.orders"] = [o for o in defect["tables"]["public.orders"] if o["id"] != 12]
    fixed = json.loads(json.dumps(defect))
    fixed["tables"]["public.order_items"] = [i for i in fixed["tables"]["public.order_items"] if i["order_id"] != 12]
    return {"defect": defect, "fixed": fixed}


def validation_body(result: dict[str, Any]) -> dict[str, Any]:
    """The JSON the oracle sees: verdict-relevant fields only, never row values."""
    violations = [
        {"kind": v.get("kind"), "table": v.get("table"), "constraint": v.get("constraint")}
        for v in result.get("violations", [])
    ]
    violations.sort(key=lambda v: (str(v["kind"]), str(v["table"]), str(v["constraint"])))
    return {"valid": bool(result.get("valid")), "violations": violations}


def windows_preconditions(toolchain: dict[str, str | None], binary: Path, host: str) -> list[dict[str, Any]]:
    """Typed BLOCKED reasons of the Windows/MSVC profile (empty when the host qualifies)."""
    reasons: list[dict[str, Any]] = []
    if host != "win32":
        reasons.append(
            {"component": "windows-host", "detail": f"this host is {host}", "remediation": "run on a Windows host"}
        )
    if toolchain.get("cl") is None:
        reasons.append(
            {
                "component": "msvc",
                "detail": "cl.exe is not on PATH",
                "remediation": "run from a Visual Studio developer environment (vcvars64, ilammy/msvc-dev-cmd)",
            }
        )
    rustc = toolchain.get("rustc") or ""
    if f"host: {MSVC_TRIPLE}" not in rustc:
        reasons.append(
            {
                "component": "rust-msvc",
                "detail": f"rustc host is not {MSVC_TRIPLE}",
                "remediation": "rustup default stable-x86_64-pc-windows-msvc",
            }
        )
    if not binary.is_file():
        reasons.append(
            {
                "component": "engine",
                "detail": f"{binary.name} was not built",
                "remediation": "uv run python -m bugclone_engine.build --mode native",
            }
        )
    return reasons


async def run_windows(args: argparse.Namespace) -> int:
    from bugclone_domain.models.dataset import DatasetSchema, Fixture
    from bugclone_engine import golden, reference
    from bugclone_engine.client import EngineCallError, EngineClient

    out: Path = args.out
    report: dict[str, Any] = {
        "gate": "windows-msvc",
        "host": _host_facts(),
        "oracle": engine_oracle().model_dump(mode="json"),
    }
    started = time.monotonic()
    toolchain = {
        "rustc": _tool_line(["rustc", "-vV"], max_lines=10),  # the host: line is the 5th
        "cargo": _tool_line(["cargo", "-V"]),
        "cl": _tool_line(["cl"]),
    }
    report["toolchain"] = toolchain
    binary = Path(args.engine_bin)
    reasons = windows_preconditions(toolchain, binary, sys.platform)
    if reasons:
        return blocked(report, out, reasons)
    schema = DatasetSchema.model_validate(golden.SHOP_SCHEMA)
    report["engine_binary"] = {"name": binary.name, "sha256": content_hash(binary)}
    async with EngineClient(binary=str(binary), timeout_s=120) as engine:
        report["engine_info"] = (await engine.info()).model_dump(mode="json")
    attempts: dict[str, list[Attempt]] = {}
    for variant, data in shop_datasets().items():
        fixture = Fixture.model_validate(data)
        expected = validation_body(reference.validate_dict(golden.SHOP_SCHEMA, data))
        rows: list[Attempt] = []
        for index in range(ATTEMPTS_PER_VARIANT):
            t0 = time.monotonic()
            began = datetime.now(UTC)
            errors: list[str] = []
            body: dict[str, Any] | None = None
            pid: int | None = None
            try:
                async with EngineClient(binary=str(binary), timeout_s=120) as engine:  # fresh process per attempt
                    result = await engine.validate(schema, fixture)
                    pid = engine.pid
                body = validation_body(result.model_dump(mode="json"))
            except EngineCallError as exc:
                errors.append(f"engine call failed: {exc.code.value}")
            finished = datetime.now(UTC)
            observation = CommandObservation(
                phase="actions", command=ENGINE_COMMAND, exit_code=0 if body is not None else None, json_body=body
            )
            receipt = command_receipt(
                observation,
                candidate_hash=f"dataset:{variant}",
                runtime_id=f"engine-pid-{pid}",
                started_at=began,
                finished_at=finished,
                errors=errors,
            )
            details = {"agrees_with_python_reference": body == expected, "engine_pid": pid}
            rows.append(Attempt(variant, index, receipt, time.monotonic() - t0, details))
        attempts[variant] = rows
    report["attempts"] = attempt_rows([*attempts["defect"], *attempts["fixed"]])
    report["cases"] = gate_cases(engine_oracle(), attempts["defect"], attempts["fixed"])
    agreement = all(a.details["agrees_with_python_reference"] for rows in attempts.values() for a in rows)
    report["reference_agreement"] = agreement
    if not agreement:
        report["failures"] = ["engine results disagree with the Python reference"]
    report["duration_s"] = round(time.monotonic() - started, 1)
    return finish(report, out)


# ------------------------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Stage 22 gate runs (iOS Simulator, Windows/MSVC)")
    sub = parser.add_subparsers(dest="gate", required=True)
    ios = sub.add_parser("ios", help="iOS Simulator gate on a macOS host with Xcode")
    ios.add_argument("--defect-app", type=Path, required=True)
    ios.add_argument("--defect-xctestrun", type=Path, required=True)
    ios.add_argument("--fixed-app", type=Path, required=True)
    ios.add_argument("--fixed-xctestrun", type=Path, required=True)
    ios.add_argument("--os-version", default="auto", help="iOS runtime version, or 'auto' for the newest available")
    ios.add_argument("--device-type", default="iPhone 15")
    ios.add_argument("--test-timeout", type=float, default=900)
    ios.add_argument("--work-dir", type=Path, default=Path("build/native-gate/ios-work"))
    ios.add_argument("--out", type=Path, default=Path("build/native-gate/ios.json"))
    win = sub.add_parser("windows-msvc", help="native Windows/MSVC engine gate")
    win.add_argument("--engine-bin", required=True, help="bugclone-engine.exe built for x86_64-pc-windows-msvc")
    win.add_argument("--out", type=Path, default=Path("build/native-gate/windows-msvc.json"))
    args = parser.parse_args(argv)
    if args.gate == "ios":
        return asyncio.run(run_ios(args))
    return asyncio.run(run_windows(args))


if __name__ == "__main__":
    raise SystemExit(main())
