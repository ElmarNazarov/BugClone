# SPDX-License-Identifier: Apache-2.0
"""Device runs: a reproduce run whose approved plan names a ``DeviceTarget`` (FP-18..20, FT-14..16, Master §19.8).

API/CLI -> run -> this workflow -> device adapter -> oracle -> verification gate -> signed capsule:

1. **plan**: the LAUNCH_PLAN approval covers the whole plan, so the human approves the oracle, the device profile
   and the two build digests together;
2. **provision**: both builds are located under the worker's device build root and checked against the pinned
   digests; a missing or different build fails the run before any device starts;
3. **baseline / verify**: :func:`bugclone_orchestrator.device.verify_on_device` runs a baseline, three independent
   replays (reset between them) and the control build as the negative control, as one durable activity;
4. **package**: a verified run is packaged as a signed SOURCE_REFERENCE device capsule (oracle, device target,
   reference signature, replay results, portability document with the device prerequisites); the capsule does not
   contain the builds or any SDK.

Verdicts come only from the oracle and ``aggregate_verification``; nothing here judges.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bugclone_api.services import runs
from bugclone_capsule import CapsuleInputs
from bugclone_capsule.portability import (
    AdapterRef,
    DependencyGraph,
    DevicePrerequisite,
    PortabilityDocument,
    ServiceNode,
    SourcePin,
)
from bugclone_devices.models import DeviceConfig
from bugclone_devices.target import BuildRefused, ResolvedBuild, resolve_build
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import CapsuleVariant, ExportGate, RunStatus, Stage
from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError
from bugclone_domain.models.app import AppSourceLock, AppSpec, RuntimeSpec, ServiceRole, ServiceSpec
from bugclone_domain.models.capsule import CapsulePrivacy, CapsuleRuntime, CapsuleSource, CapsuleVerification
from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.models.platform import DeviceTarget
from bugclone_domain.version import TOOL_VERSION
from bugclone_orchestrator.device import DeviceBlocked, DeviceSessionFailed, DeviceVerification, verify_on_device
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.signals import RetryLater
from bugclone_orchestrator.workflow.gates import launch_plan_gate

if TYPE_CHECKING:
    from bugclone_orchestrator.workflow.reproduce import ReproduceWorkflow

log = get_logger("device-run")
DEVICE_LAUNCH_SCHEMA = "bugclone.device-launch.v1"
DEVICE_SERVICE = "device-app"
#: Executables the replaying host must provide per platform (recorded in the portability document).
HOST_TOOLS: dict[str, list[str]] = {
    "android": ["adb", "emulator"],
    "ios": ["xcrun", "xcodebuild"],
    "electron": ["node", "xvfb-run"],
}
HOST_REQUIREMENTS: dict[str, list[str]] = {
    "android": ["linux-kvm", "android-sdk", "android-system-image"],
    "ios": ["macos", "xcode", "ios-simulator-runtime"],
    "electron": ["linux-display-or-xvfb", "nodejs", "electron-runtime"],
}


def adapter_name(target: DeviceTarget) -> str:
    return f"device-{target.profile.platform}"


def device_app_spec(target: DeviceTarget, *, commit: str | None, snapshot_sha256: str | None, profile: Any) -> AppSpec:
    """The capsule's AppSpec of a device case: one logical service (the app on the device), no containers."""
    return AppSpec(
        source=AppSourceLock(commit=commit, snapshot_sha256=snapshot_sha256),
        adapter=adapter_name(target),
        services=[ServiceSpec(name=DEVICE_SERVICE, role=ServiceRole.FRONTEND)],
        runtime=RuntimeSpec(profile=profile),
        fixture_hook=None,
        notes=[
            f"device case: the application runs on the {target.profile.platform} device adapter "
            f"({target.profile.automation_driver}), not as a container"
        ],
    )


def device_launch_template(target: DeviceTarget, app: AppSpec, oracle_sha256: str, replays: int) -> dict[str, Any]:
    return {
        "schema_version": DEVICE_LAUNCH_SCHEMA,
        "app_spec_hash": content_hash(app),
        "platform": target.profile.platform,
        "driver": target.driver,
        "profile": target.profile.model_dump(mode="json"),
        "case_build": target.case_build.model_dump(mode="json"),
        "control_build": target.control_build.model_dump(mode="json"),
        "oracle_sha256": oracle_sha256,
        "replays": replays,
        "negative_control": "control_build",
    }


def device_portability(target: DeviceTarget, *, source: Any, profile: Any, adapter_version: str) -> PortabilityDocument:
    platform = target.profile.platform
    return PortabilityDocument(
        support_profile_ids=[f"{adapter_name(target)}@{adapter_version}/none/{profile.value.lower()}"],
        run_profile=profile,
        adapters=[AdapterRef(kind="device", name=adapter_name(target), version=adapter_version)],
        source=SourcePin(
            kind=source.kind.value,
            commit=source.commit_sha,
            snapshot_sha256=source.snapshot_sha256,
            subdir=source.subdir,
        ),
        dependency_graph=DependencyGraph(
            services=[ServiceNode(name=DEVICE_SERVICE, role="device")], start_order=[DEVICE_SERVICE]
        ),
        device_prerequisites=[
            DevicePrerequisite(
                profile_id=target.profile.profile_id,
                platform=platform,
                os_version=target.profile.os_version,
                automation_driver=target.profile.automation_driver,
                image_ref=target.profile.image_ref if platform != "electron" else None,
                host_tools=list(HOST_TOOLS[platform]),
            )
        ],
        host_requirements=list(HOST_REQUIREMENTS[platform]),
    )


def device_limitations(target: DeviceTarget, verification: DeviceVerification) -> list[str]:
    out = [
        f"Device case on {target.profile.platform} {target.profile.os_version} "
        f"({target.profile.automation_driver}); replay needs a compatible device host and the pinned builds.",
        "The negative control is the known-good control build of the same app, run once in a fresh session "
        "with the same oracle.",
    ]
    if not verification.cleanup_ok:
        out.append("A device session left per-session resources behind (see the reproduction report).")
    return out


class DeviceRunWorkflow:
    """The device branch of :class:`ReproduceWorkflow` (shares its handle, inputs and completion)."""

    def __init__(self, wf: ReproduceWorkflow, plan: TestPlan) -> None:
        assert plan.device is not None
        self.wf = wf
        self.ctx = wf.ctx
        self.plan = plan
        self.target: DeviceTarget = plan.device

    async def execute(self) -> None:
        wf = self.wf
        inputs = wf.inputs
        assert inputs is not None and wf.principal_id is not None
        await wf.advance(RunStatus.INGESTING, "reading the device case")
        await wf.handle.stage(Stage.INGEST)
        await wf.advance(RunStatus.PLANNING, "planning the device reproduction")
        await wf.handle.stage(Stage.PLAN)
        if inputs.source is None:
            raise ValidationFailedError(
                "a device case needs the application source registered for the case (provenance of the capsule)",
                details={"remediation": "register the app source snapshot for the case and start a new run"},
            )
        await launch_plan_gate(self.ctx, case_id=inputs.case_id, plan=self.plan, requested_by=wf.principal_id)
        await wf.advance(RunStatus.PROVISIONING, "checking the pinned device builds")
        await wf.handle.stage(Stage.PROVISION)
        case_build, control_build = await self._resolve_builds()
        await wf.handle.checkpoint()
        await wf.advance(RunStatus.BASELINE, "running the baseline on the device")
        await wf.handle.stage(Stage.BASELINE)
        verification = await self._verify(case_build, control_build)
        await wf.advance(RunStatus.VERIFYING, "device replays and negative control done")
        await wf.handle.stage(Stage.VERIFY)
        await self._record_results(verification)
        if verification.reference is not None:
            reference = verification.reference
            await wf.record(lambda s: runs.record_reference_signature(s, wf.run_id, reference))
        wf.replays = verification.replays
        wf.limitations.extend(device_limitations(self.target, verification))
        summary = verification.summary
        capsule_id = None
        from bugclone_orchestrator.workflow.reproduce import PACKAGED_VERDICTS

        if summary.verdict in PACKAGED_VERDICTS:
            await wf.advance(RunStatus.PACKAGING, "packaging the device capsule")
            await wf.handle.stage(Stage.PACKAGE)
            capsule_id = await self._package(verification)
        report = {
            "device": self._device_report(verification),
            "capsule_id": capsule_id,
            "reference_origin": "device_baseline" if verification.reference is not None else None,
            "limitations": list(dict.fromkeys(wf.limitations)),
            **wf.report_extra,
        }
        await wf.complete(summary.verdict, summary, report, export_gate=wf.export_gate)

    # ------------------------------------------------------------------ steps
    async def _resolve_builds(self) -> tuple[ResolvedBuild, ResolvedBuild]:
        root = self.ctx.device_builds_dir()

        def resolve() -> tuple[ResolvedBuild, ResolvedBuild]:
            return resolve_build(root, self.target.case_build), resolve_build(root, self.target.control_build)

        try:
            return await asyncio.to_thread(resolve)
        except BuildRefused as exc:
            raise ValidationFailedError(
                f"device build refused ({exc.code}): {exc.detail}",
                details={
                    "rule": exc.code,
                    "remediation": "place the approved builds under the device worker's build root "
                    "(BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR) or submit a plan with their actual digests",
                },
            ) from exc

    def _device_config(self) -> DeviceConfig:
        cfg = self.ctx.config
        work = Path(self.ctx.home) / "devices" / self.wf.run_id
        work.mkdir(parents=True, exist_ok=True)
        return DeviceConfig(
            work_dir=work, boot_timeout_s=cfg.device_boot_timeout_s, install_timeout_s=cfg.device_install_timeout_s
        )

    async def _verify(self, case_build: ResolvedBuild, control_build: ResolvedBuild) -> DeviceVerification:
        wf = self.wf
        spec = self.plan.oracle
        key = f"device:verify:{self.plan.spec_hash()[7:23]}"

        async def progress(message: str, done: int, total: int) -> None:
            if message != "baseline":
                await wf.advance(RunStatus.VERIFYING, "device replays")
            await wf.handle.progress(Stage.VERIFY if message != "baseline" else Stage.BASELINE, done, total, message)

        main_loop = asyncio.get_running_loop()

        def on_main_loop(fn: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., Coroutine[Any, Any, None]]:
            async def call(*args: Any) -> None:
                await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(fn(*args), main_loop))

            return call

        async def on_device() -> DeviceVerification:
            adapter = self.ctx.device_adapter(self.target.profile, self._device_config())
            return await verify_on_device(
                adapter,
                self.target,
                spec,
                case_build,
                control_build,
                label=wf.run_id,
                replays=max(spec.repetitions, 3),
                infra_retries=self.ctx.config.infra_retries,
                xcuitest_timeout_s=self.ctx.config.device_xcuitest_timeout_s,
                progress=on_main_loop(progress),
                checkpoint=on_main_loop(wf.handle.checkpoint),
                evaluator=self.ctx.oracle,
            )

        async def run() -> dict[str, Any]:
            try:
                # Device tools run for minutes (simulator boot, xcodebuild): the device session gets its own event
                # loop in a worker thread, so nothing it does can starve this loop's run lease renewal.
                verification = await asyncio.to_thread(asyncio.run, on_device())
            except DeviceBlocked as exc:
                raise BackendUnavailableError(
                    f"the device host cannot run profile {self.target.profile.profile_id}: {exc}",
                    details={
                        "remediation": exc.remediation,
                        "capability": [r.model_dump(mode="json") for r in exc.reports],
                    },
                ) from exc
            except DeviceSessionFailed as exc:
                raise RetryLater(f"device session failed to start: {exc}") from exc
            return verification.to_json()

        data = await self.ctx.activity(wf.run_id, key, run)
        return DeviceVerification.from_json(data)

    async def _record_results(self, verification: DeviceVerification) -> None:
        labelled = []
        if verification.baseline is not None:
            labelled.append(("baseline", verification.baseline))
        labelled += [(f"replay:{i}", r) for i, r in enumerate(verification.replays, start=1)]
        if verification.negative is not None:
            labelled.append(("negative", verification.negative))
        async with self.ctx.database.transaction() as session:
            for name, result in labelled:
                await runs.record_oracle_run(session, self.wf.run_id, result, logical_key=f"device:{name}")

    def _device_report(self, verification: DeviceVerification) -> dict[str, Any]:
        return {
            "platform": self.target.profile.platform,
            "profile_id": self.target.profile.profile_id,
            "driver": self.target.driver,
            "case_build": self.target.case_build.model_dump(mode="json"),
            "control_build": self.target.control_build.model_dump(mode="json"),
            "reference_signature_id": verification.reference.signature_id if verification.reference else None,
            "baseline": verification.baseline.outcome.value if verification.baseline else None,
            "replays": [r.outcome.value for r in verification.replays],
            "negative_control": verification.negative.outcome.value if verification.negative else "NOT_RUN",
            "attempts": verification.attempts,
            "cleanup": verification.cleanup,
            "cleanup_ok": verification.cleanup_ok,
            # components and levels only: details can carry host paths
            "capability": [{k: c.get(k) for k in ("component", "level", "version")} for c in verification.capability],
            "tool_versions": verification.tool_versions,
        }

    # ------------------------------------------------------------------ packaging
    def capsule_inputs(self, verification: DeviceVerification, *, capsule_id: str) -> CapsuleInputs:
        wf = self.wf
        inputs = wf.inputs
        assert inputs is not None and inputs.source is not None
        from bugclone_orchestrator.workflow.packaging import _expected_text

        source = inputs.source
        profile = inputs.run.profile
        adapter = self.ctx.device_adapter(self.target.profile, self._device_config())
        adapter_version = str(getattr(adapter.manifest(), "version", "1"))
        app = device_app_spec(
            self.target, commit=source.commit_sha, snapshot_sha256=source.snapshot_sha256, profile=profile
        )
        spec = self.plan.oracle
        summary = verification.summary
        report = {
            "schema_version": "bugclone.reproduction-report.v1",
            "case_id": inputs.case_id,
            "run_id": wf.run_id,
            "verdict": summary.verdict.value,
            "verification": summary.model_dump(mode="json"),
            "plan_id": self.plan.plan_id,
            "oracle_id": spec.oracle_id,
            "app_spec_hash": content_hash(app),
            "reference_origin": "device_baseline",
            "negative_control": verification.negative.outcome.value if verification.negative else "NOT_RUN",
            "negative_control_kind": "control_build",
            "device": self._device_report(verification),
        }
        replays = max(spec.repetitions, 3)
        return CapsuleInputs(
            capsule_id=capsule_id,
            case_id=inputs.case_id,
            run_id=wf.run_id,
            created_at=inputs.run.created_at,
            title=inputs.case_title[:300] or "BugClone device reproduction",
            expected_result=_expected_text(inputs.case_expected, spec.oracle_id),
            tool_version=TOOL_VERSION,
            variant=CapsuleVariant.SOURCE_REFERENCE,
            verdict=summary.verdict,
            source=CapsuleSource(
                kind=source.kind,
                commit=source.commit_sha,
                snapshot_sha256=source.snapshot_sha256,
                source_included=False,
                requires_authorized_checkout=True,
                repo_uri_redacted=source.repo_uri_redacted,
            ),
            runtime=CapsuleRuntime(profile=profile, adapter=app.adapter, adapter_version=adapter_version),
            data_mode=inputs.run.data_mode,
            reference_signature_id=verification.reference.signature_id if verification.reference else None,
            verification=CapsuleVerification(
                matched_replays=summary.matched_replays,
                total_replays=summary.total_replays,
                negative_control=summary.negative_control,
            ),
            privacy=CapsulePrivacy(gate=ExportGate.PASSED),
            app_spec=app,
            launch_template=device_launch_template(self.target, app, spec.spec_hash(), replays),
            schema_sql="-- device case: no database\n",
            fixture_sql="-- device case: the oracle runs against the installed build's initial state\n",
            oracle=spec,
            normalized_reference=verification.reference,
            replay_results=[*verification.replays, *([verification.negative] if verification.negative else [])],
            reproduction_report=report,
            privacy_report={"gate": "NOT_RUN", "scope": "provisional"},
            limitations=list(dict.fromkeys(wf.limitations)),
            license_note=source.license_note,
            portability=device_portability(
                self.target, source=source, profile=profile, adapter_version=adapter_version
            ),
            device_target=self.target,
        )

    async def _package(self, verification: DeviceVerification) -> str | None:
        from bugclone_orchestrator.workflow.packaging import (
            build_and_store,
            ensure_capsule_row,
            gate_inputs,
            privacy_summary,
            store_inputs,
        )

        wf = self.wf
        inputs = wf.inputs
        assert inputs is not None and wf.principal_id is not None
        principal = wf.principal_id
        capsule_id = await ensure_capsule_row(
            self.ctx,
            project_id=inputs.project_id,
            case_id=inputs.case_id,
            run_id=wf.run_id,
            principal_id=principal,
            variant=CapsuleVariant.SOURCE_REFERENCE,
        )
        draft = self.capsule_inputs(verification, capsule_id=capsule_id)

        async def gate_and_store() -> dict[str, Any]:
            gated = await gate_inputs(self.ctx, draft, sensitive=[])
            artifact = await store_inputs(self.ctx, project_id=inputs.project_id, inputs=gated, principal_id=principal)
            return {
                "gate": gated.privacy.gate.value,
                "inputs_artifact_id": artifact,
                "inputs": gated.model_dump(mode="json"),
            }

        receipt = await self.ctx.activity(wf.run_id, f"package:gate:{capsule_id}", gate_and_store)
        gated = CapsuleInputs.model_validate(receipt["inputs"])
        wf.report_extra["capsule_inputs_artifact_id"] = receipt["inputs_artifact_id"]
        wf.report_extra["export_gate"] = gated.privacy.gate.value
        wf.export_gate = gated.privacy.gate
        if gated.privacy.gate == ExportGate.BLOCKED:
            wf.report_extra["privacy_findings"] = privacy_summary(gated.privacy_report)
            wf.limitations.append("the privacy leak gate blocked the capsule; nothing was packaged for export")
            return None

        async def build() -> dict[str, Any]:
            return await build_and_store(
                self.ctx, project_id=inputs.project_id, capsule_id=capsule_id, inputs=gated, principal_id=principal
            )

        built = await self.ctx.activity(wf.run_id, f"package:capsule:{capsule_id}", build)
        wf.report_extra["capsule_artifact_id"] = built["artifact_id"]
        wf.report_extra["capsule_manifest_hash"] = built["manifest_hash"]
        await wf.handle.checkpoint()
        return capsule_id


__all__ = ["DeviceRunWorkflow", "device_app_spec", "device_launch_template", "device_portability"]
