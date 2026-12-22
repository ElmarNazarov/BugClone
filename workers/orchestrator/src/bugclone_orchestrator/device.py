# SPDX-License-Identifier: Apache-2.0
"""Device verification procedure shared by device runs and device capsule replays (FP-18..20, FT-14..16, FT-24).

One procedure, two callers: the reproduce workflow (a run whose approved plan names a ``DeviceTarget``) and the
offline replay of a device capsule. On the case build it runs a baseline (runs only; a replay compares with the
capsule's reference instead), then ``replays`` independent attempts with the profile's reset between them, then
one attempt on the control build in a fresh session as the negative control. Every attempt becomes an
``ExecutionReceipt``; the deterministic oracle judges each one and ``aggregate_verification`` decides the verdict.
Attempts that end in an infrastructure outcome are run again (``infra_retries``), never judged as a match.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.models import DeviceConfig, DeviceSession, DeviceUnavailable, overall_level
from bugclone_devices.registry import adapter_for
from bugclone_devices.target import ResolvedBuild, install_artifact, run_attempt, session_profile
from bugclone_domain.enums import OracleOutcome, SupportLevel
from bugclone_domain.models.common import utcnow
from bugclone_domain.models.oracle import (
    ExecutionReceipt,
    InfraStatus,
    OracleResult,
    OracleSpec,
    ReferenceSignature,
    VerificationSummary,
)
from bugclone_domain.models.platform import CapabilityReport, DeviceProfile, DeviceTarget
from bugclone_oracle import INFRA_OUTCOMES, DefaultOracleEvaluator, aggregate_verification, reference_from_result

AdapterFactory = Callable[[DeviceProfile, DeviceConfig], DeviceAdapter]
Progress = Callable[[str, int, int], Awaitable[None]]
Checkpoint = Callable[[], Awaitable[None]]
USABLE_LEVELS = (SupportLevel.SUPPORTED, SupportLevel.EXPERIMENTAL)


def default_adapter_factory(profile: DeviceProfile, config: DeviceConfig) -> DeviceAdapter:
    return adapter_for(profile, config)


class DeviceBlocked(Exception):
    """The host cannot run the profile (a missing SDK, simulator runtime, display, ...): typed, never simulated."""

    def __init__(self, reports: list[CapabilityReport]) -> None:
        self.reports = reports
        bad = [r for r in reports if r.level not in USABLE_LEVELS]
        super().__init__("; ".join(f"{r.component}: {r.detail}" for r in bad)[:900] or "device host unsupported")

    @property
    def remediation(self) -> str:
        notes = [r.remediation for r in self.reports if r.level not in USABLE_LEVELS and r.remediation]
        return "; ".join(dict.fromkeys(notes))[:500] or "run the case on a device host that supports the profile"


class DeviceSessionFailed(Exception):
    """A device session could not be started (boot or install failed): an infrastructure problem, retryable."""


@dataclass
class DeviceVerification:
    """Everything the procedure observed; the verdict is ``summary.verdict`` (from the verification gate)."""

    baseline: OracleResult | None
    reference: ReferenceSignature | None
    replays: list[OracleResult]
    negative: OracleResult | None
    summary: VerificationSummary
    attempts: list[dict[str, Any]] = field(default_factory=list)
    cleanup: list[dict[str, Any]] = field(default_factory=list)
    capability: list[dict[str, Any]] = field(default_factory=list)
    tool_versions: dict[str, str] = field(default_factory=dict)

    @property
    def cleanup_ok(self) -> bool:
        return all(not c.get("leftovers") for c in self.cleanup)

    def results(self) -> list[OracleResult]:
        """Judged results in execution order (baseline, replays, negative control)."""
        out = [self.baseline] if self.baseline is not None else []
        return [*out, *self.replays, *([self.negative] if self.negative is not None else [])]

    def to_json(self) -> dict[str, Any]:
        return {
            "baseline": self.baseline.model_dump(mode="json") if self.baseline else None,
            "reference": self.reference.model_dump(mode="json") if self.reference else None,
            "replays": [r.model_dump(mode="json") for r in self.replays],
            "negative": self.negative.model_dump(mode="json") if self.negative else None,
            "summary": self.summary.model_dump(mode="json"),
            "attempts": self.attempts,
            "cleanup": self.cleanup,
            "capability": self.capability,
            "tool_versions": self.tool_versions,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DeviceVerification:
        return cls(
            baseline=OracleResult.model_validate(data["baseline"]) if data.get("baseline") else None,
            reference=ReferenceSignature.model_validate(data["reference"]) if data.get("reference") else None,
            replays=[OracleResult.model_validate(r) for r in data.get("replays", [])],
            negative=OracleResult.model_validate(data["negative"]) if data.get("negative") else None,
            summary=VerificationSummary.model_validate(data["summary"]),
            attempts=list(data.get("attempts", [])),
            cleanup=list(data.get("cleanup", [])),
            capability=list(data.get("capability", [])),
            tool_versions=dict(data.get("tool_versions", {})),
        )


def _reset_failure(
    adapter: DeviceAdapter,
    session: DeviceSession,
    build: ResolvedBuild,
    run_id: str,
    attempt_id: str,
    exc: ActionFailed,
) -> ExecutionReceipt:
    now = utcnow()
    return ExecutionReceipt(
        receipt_id=f"receipt-{attempt_id}",
        run_id=run_id,
        runtime_id=f"{adapter.platform}:{session.session_id}",
        candidate_hash=build.candidate_hash,
        started_at=now,
        finished_at=now,
        infra=InfraStatus(runner_ok=False, errors=[f"reset failed: {exc.code}: {exc.detail[:200]}"]),
    )


async def _stop_and_check(adapter: DeviceAdapter, session: DeviceSession) -> dict[str, Any]:
    """Stop the session and report whether its per-session resources are gone (no residual app data)."""
    paths = [Path(session.resources[k]) for k in ("avd_home", "user_data_dir") if session.resources.get(k)]
    try:
        await adapter.stop(session)
    except ActionFailed as exc:
        return {"stopped": False, "error": exc.code, "leftovers": ["session"]}
    leftovers = [p.name for p in paths if p.exists()]
    return {
        "stopped": True,
        "checked": [p.name for p in paths],
        "leftovers": leftovers,
    }


def unmatched_attempts(verification: DeviceVerification, *, limit: int = 3) -> list[str]:
    """One line per judged attempt that neither matched the reference nor passed, with its failed UI actions."""
    lines: list[str] = []
    for attempt in verification.attempts:
        if not attempt.get("judged", True) or attempt.get("outcome") in ("MATCHED_FAILURE", "PASS"):
            continue
        errors = [f"{e.get('action')}: {e.get('error')}" for e in attempt.get("action_errors") or []]
        detail = "; ".join([*errors, *attempt.get("infra_errors", []), *attempt.get("notes", [])[:2]])
        lines.append(f"{attempt.get('kind')} {attempt.get('run_index')} was {attempt.get('outcome')}: {detail}"[:400])
    return lines[:limit]


async def verify_on_device(
    adapter: DeviceAdapter,
    target: DeviceTarget,
    spec: OracleSpec,
    case: ResolvedBuild,
    control: ResolvedBuild,
    *,
    label: str,
    reference: ReferenceSignature | None = None,
    replays: int = 3,
    infra_retries: int = 2,
    xcuitest_timeout_s: float = 1800.0,
    progress: Progress | None = None,
    checkpoint: Checkpoint | None = None,
    evaluator: DefaultOracleEvaluator | None = None,
    capability: list[CapabilityReport] | None = None,
) -> DeviceVerification:
    """Baseline (when ``reference`` is None), ``replays`` replays and the negative control on the device."""
    judge = evaluator or DefaultOracleEvaluator()
    replays = max(replays, 3)
    if capability is None:
        capability = await adapter.preflight(session_profile(target, case))
    if overall_level(capability) not in USABLE_LEVELS:
        raise DeviceBlocked(capability)
    attempts: list[dict[str, Any]] = []
    cleanup: list[dict[str, Any]] = []
    total = replays + 1 + (1 if reference is None else 0)
    done = 0

    async def tick(message: str) -> None:
        nonlocal done
        done += 1
        if progress is not None:
            await progress(message, done, total)

    async def attempt(
        session: DeviceSession,
        build: ResolvedBuild,
        kind: str,
        index: int,
        ref: ReferenceSignature | None,
        *,
        reset_first: bool,
    ) -> OracleResult:
        result: OracleResult | None = None
        for retry in range(infra_retries + 1):
            if checkpoint is not None:
                await checkpoint()
            attempt_id = f"{label}-{kind}-{index}" + (f"-retry{retry}" if retry else "")
            started = time.monotonic()
            receipt: ExecutionReceipt
            try:
                if reset_first or retry:
                    await adapter.reset(session)
            except ActionFailed as exc:
                receipt = _reset_failure(adapter, session, build, label, attempt_id, exc)
            else:
                receipt = await run_attempt(
                    adapter, session, spec, target, build, run_id=label, xcuitest_timeout_s=xcuitest_timeout_s
                )
            result = judge.evaluate_sync(
                spec, receipt, ref, run_index=index, is_negative_control=kind == "negative_control"
            )
            attempts.append(
                {
                    "attempt_id": attempt_id,
                    "kind": kind,
                    "build": build.build.path,
                    "candidate_hash": build.candidate_hash,
                    "run_index": index,
                    "infra_retry": retry,
                    "outcome": result.outcome.value,
                    "observed_signature_id": (
                        result.observed_signature.signature_id() if result.observed_signature is not None else None
                    ),
                    "observed_texts": [u.text for u in receipt.ui if u.phase == "observe"],
                    "observations": [c.json_body for c in receipt.commands][:1],
                    "infra_errors": list(receipt.infra.errors),
                    "action_errors": [
                        {
                            "phase": u.phase,
                            "step_index": u.step_index,
                            "action": u.action,
                            "error": (u.error or "")[:300],
                        }
                        for u in receipt.ui
                        if not u.ok
                    ][:5],
                    "notes": list(result.notes)[:10],
                    "duration_s": round(time.monotonic() - started, 3),
                    "judged": True,
                }
            )
            if result.outcome not in INFRA_OUTCOMES:
                break
            if retry < infra_retries:
                attempts[-1]["judged"] = False  # retried: an infrastructure outcome is never judged
        assert result is not None
        return result

    async def start(build: ResolvedBuild) -> DeviceSession:
        try:
            return await adapter.start(session_profile(target, build), install_artifact(target, build))
        except DeviceUnavailable as exc:
            raise DeviceBlocked(exc.reports) from exc
        except ActionFailed as exc:
            raise DeviceSessionFailed(f"{exc.code}: {exc.detail[:300]}") from exc

    baseline: OracleResult | None = None
    results: list[OracleResult] = []
    session = await start(case)
    try:
        if reference is None:
            baseline = await attempt(session, case, "baseline", 0, None, reset_first=False)
            if baseline.outcome == OracleOutcome.MATCHED_FAILURE:
                reference = reference_from_result(baseline, run_id=label, provenance="baseline")
            await tick("baseline")
        for index in range(1, replays + 1):
            reset = baseline is not None or index > 1
            results.append(await attempt(session, case, "replay", index, reference, reset_first=reset))
            await tick("independent replays")
    finally:
        cleanup.append(await _stop_and_check(adapter, session))

    control_session = await start(control)
    try:
        negative = await attempt(
            control_session, control, "negative_control", replays + 1, reference, reset_first=False
        )
        await tick("negative control")
    finally:
        cleanup.append(await _stop_and_check(adapter, control_session))

    summary = aggregate_verification(
        results, negative, required=replays, has_reference=reference is not None, symptom_only=spec.symptom_only
    )
    return DeviceVerification(
        baseline=baseline,
        reference=reference,
        replays=results,
        negative=negative,
        summary=summary,
        attempts=attempts,
        cleanup=cleanup,
        capability=[r.model_dump(mode="json") for r in capability],
        tool_versions=dict(getattr(adapter, "tool_versions", {}) or {}),
    )


__all__ = [
    "AdapterFactory",
    "DeviceBlocked",
    "DeviceSessionFailed",
    "DeviceVerification",
    "default_adapter_factory",
    "unmatched_attempts",
    "verify_on_device",
]
