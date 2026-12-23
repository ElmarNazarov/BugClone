# SPDX-License-Identifier: Apache-2.0
"""Offline replay of a device capsule (FP-18..20, FP-28, FT-24): no API, no model, the device adapter only.

The capsule is already verified and extracted (hashes, signature, layout). The replay then checks, before any
device starts, that the launch template matches the capsule's AppSpec and device target, that both pinned builds
are present under the device build root with their digests, and that the device host supports the profile
(adapter preflight). Missing prerequisites end the replay ``FAILED``/blocked with remediation. Otherwise it runs
``repetitions`` fresh replays on the case build, compared with the capsule's normalized reference, and the control
build once as the negative control; ``aggregate_verification`` decides the verdict.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import yaml

from bugclone_devices.models import DeviceConfig, overall_level
from bugclone_devices.target import BuildRefused, ResolvedBuild, resolve_build, session_profile
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import Verdict
from bugclone_domain.errors import IntegrityError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.oracle import OracleSpec, ReferenceSignature
from bugclone_domain.models.platform import CapabilityReport, DeviceTarget
from bugclone_orchestrator.config import ENV_PREFIX
from bugclone_orchestrator.device import (
    USABLE_LEVELS,
    AdapterFactory,
    DeviceBlocked,
    DeviceSessionFailed,
    default_adapter_factory,
    unmatched_attempts,
    verify_on_device,
)
from bugclone_orchestrator.models import PrerequisiteCheck, ReplayResult

DEVICE_TARGET_FILE = "app/device-target.json"


def _exit_code(verdict: Verdict) -> int:
    from bugclone_orchestrator.replay import _replay_exit

    return _replay_exit(verdict)


def builds_root(device_builds: Path | None, home: Path) -> Path:
    if device_builds is not None:
        return Path(device_builds)
    configured = os.environ.get(f"{ENV_PREFIX}DEVICE_BUILDS_DIR")
    return Path(configured) if configured else home / "device-builds"


def load_device_capsule(root: Path) -> tuple[DeviceTarget, OracleSpec, ReferenceSignature | None]:
    """Target, oracle and reference of an extracted device capsule; the launch template must agree with them."""
    target = DeviceTarget.model_validate_json((root / DEVICE_TARGET_FILE).read_text(encoding="utf-8"))
    oracle = OracleSpec.model_validate(yaml.safe_load((root / "tests" / "oracle.yaml").read_text(encoding="utf-8")))
    app = AppSpec.model_validate(yaml.safe_load((root / "app" / "resolved-appspec.yaml").read_text(encoding="utf-8")))
    template = yaml.safe_load((root / "app" / "launch-template.yaml").read_text(encoding="utf-8"))
    if not isinstance(template, dict) or template.get("app_spec_hash") != content_hash(app):
        raise IntegrityError("the device launch template was not compiled from the capsule's AppSpec")
    for key in ("case_build", "control_build"):
        if template.get(key) != getattr(target, key).model_dump(mode="json"):
            raise IntegrityError(f"the device launch template names a different {key} than app/device-target.json")
    if template.get("oracle_sha256") != oracle.spec_hash():
        raise IntegrityError("the device launch template was compiled for a different oracle")
    reference_path = root / "evidence" / "normalized-reference.json"
    reference = (
        ReferenceSignature.model_validate_json(reference_path.read_text(encoding="utf-8"))
        if reference_path.is_file()
        else None
    )
    return target, oracle, reference


def _build_checks(root: Path, target: DeviceTarget) -> tuple[list[PrerequisiteCheck], dict[str, ResolvedBuild]]:
    checks: list[PrerequisiteCheck] = []
    resolved: dict[str, ResolvedBuild] = {}
    for key in ("case_build", "control_build"):
        build = getattr(target, key)
        try:
            resolved[key] = resolve_build(root, build)
        except BuildRefused as exc:
            checks.append(
                PrerequisiteCheck(
                    kind="device",
                    name=f"{key}:{build.path}",
                    required=build.sha256,
                    found=exc.code,
                    ok=False,
                    remediation=f"place the pinned {key.replace('_', ' ')} at <device builds>/{build.path} "
                    "(--device-builds); its content digest must equal the capsule's",
                )
            )
        else:
            checks.append(
                PrerequisiteCheck(
                    kind="device", name=f"{key}:{build.path}", required=build.sha256, found=build.sha256, ok=True
                )
            )
    return checks, resolved


def _capability_checks(reports: list[CapabilityReport]) -> list[PrerequisiteCheck]:
    return [
        PrerequisiteCheck(
            kind="device",
            name=r.component,
            required="supported",
            found=f"{r.level.value}: {r.detail}"[:300],
            ok=r.level in USABLE_LEVELS,
            remediation=r.remediation,
        )
        for r in reports
    ]


async def replay_device_capsule(
    root: Path,
    report: Any,
    *,
    jail: Path,
    home: Path,
    device_builds: Path | None = None,
    repetitions: int | None = None,
    adapter_factory: AdapterFactory | None = None,
    started: float | None = None,
) -> ReplayResult:
    """Replay the extracted device capsule at ``root`` (see the module docstring)."""
    t0 = started if started is not None else time.monotonic()
    manifest = report.manifest
    base: dict[str, Any] = {
        "capsule_id": manifest.capsule_id,
        "manifest_hash": report.manifest_hash or manifest.manifest_hash(),
        "capsule_verdict": manifest.verdict,
        "signature_verified": report.signature_verified,
        "source": "not needed: device capsules replay the pinned builds",
        "source_verified": False,
    }

    def elapsed() -> int:
        return int((time.monotonic() - t0) * 1000)

    target, oracle, reference = await asyncio.to_thread(load_device_capsule, root)
    if reference is None:
        return ReplayResult(
            status="FAILED",
            error_code="REFERENCE_MISSING",
            message="the device capsule has no normalized reference signature to compare with",
            duration_ms=elapsed(),
            **base,
        )
    build_root = builds_root(device_builds, home)
    checks, resolved = await asyncio.to_thread(_build_checks, build_root, target)
    work = jail / "devices"
    work.mkdir(parents=True, exist_ok=True)
    factory = adapter_factory or default_adapter_factory
    adapter = factory(target.profile, DeviceConfig(work_dir=work, boot_timeout_s=900, install_timeout_s=600))
    profile_build = resolved.get("case_build")
    profile = session_profile(target, profile_build) if profile_build is not None else target.profile
    capability = await adapter.preflight(profile)
    checks += _capability_checks(capability)
    missing = [c for c in checks if not c.ok]
    limitations = [
        f"device replay on {target.profile.platform} {target.profile.os_version} with the pinned builds under "
        f"{build_root.name}/; no AI model is used"
    ]
    if missing or overall_level(capability) not in USABLE_LEVELS:
        remediation = "; ".join(dict.fromkeys(c.remediation for c in missing if c.remediation))
        return ReplayResult(
            status="FAILED",
            blocked=True,
            error_code="PREREQUISITES_MISSING",
            message=f"{len(missing)} device capsule prerequisite(s) are missing on this host",
            reasons=[f"{c.name}: {c.found}" for c in missing][:10],
            remediation=remediation or None,
            prerequisites=checks,
            limitations=limitations,
            duration_ms=elapsed(),
            **base,
        )
    reps = max(repetitions or oracle.repetitions, 3)
    try:
        verification = await verify_on_device(
            adapter,
            target,
            oracle,
            resolved["case_build"],
            resolved["control_build"],
            label=f"replay-{new_id()[:8]}",
            reference=reference,
            replays=reps,
            capability=capability,
        )
    except (DeviceBlocked, DeviceSessionFailed) as exc:
        return ReplayResult(
            status="FAILED",
            blocked=isinstance(exc, DeviceBlocked),
            error_code="DEVICE_UNAVAILABLE",
            message=str(exc)[:500],
            prerequisites=checks,
            limitations=limitations,
            duration_ms=elapsed(),
            **base,
        )
    summary = verification.summary
    limitations.extend(unmatched_attempts(verification))
    if not verification.cleanup_ok:
        limitations.append(
            "a device session left per-session resources behind: " + json.dumps(verification.cleanup)[:300]
        )
    return ReplayResult(
        status="COMPLETED",
        verdict=summary.verdict,
        repetitions=reps,
        verification=summary,
        results=verification.replays,
        negative_control=verification.negative,
        matches_capsule=summary.verdict == manifest.verdict,
        reasons=summary.reasons,
        prerequisites=checks,
        limitations=limitations,
        exit_code=_exit_code(summary.verdict),
        duration_ms=elapsed(),
        **base,
    )


__all__ = ["builds_root", "load_device_capsule", "replay_device_capsule"]
