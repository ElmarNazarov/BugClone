# SPDX-License-Identifier: Apache-2.0
"""Packaging: privacy leak gate -> ``bugclone_capsule.build_capsule`` -> ``.bcz`` -> artifact store ->
``services.capsules.record_built`` (Master §7.6, §11, FR-29..FR-31, TH-11).

The leak gate scans exactly the files that would be exported: the capsule is first rendered with a
provisional gate into a private temporary directory, every exported file except the manifest,
checksums and the privacy report itself is scanned, and only then is the real capsule written with
the gate decision. A BLOCKED gate produces no capsule (the run still completes and says why).
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bugclone_api.db.models import Capsule
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import capsules as capsule_service
from bugclone_capsule import CapsuleInputs, ExtraFile, PackagedExperiment, build_capsule, write_bcz
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ArtifactRole,
    CapsuleVariant,
    CapsuleVerificationState,
    DataClassification,
    ExportGate,
    RunStatus,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.capsule import (
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
    ExperimentSummary,
)
from bugclone_domain.models.dataset import DatasetSpec, Fixture
from bugclone_domain.models.oracle import OracleResult, VerificationSummary
from bugclone_domain.version import TOOL_VERSION
from bugclone_oracle import render_playwright, render_pytest
from bugclone_orchestrator.datasets import render_fixture_sql
from bugclone_orchestrator.evaluation import NEGATIVE_ORACLE_FILE
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.portability import capsule_portability
from bugclone_orchestrator.signing import signing_key
from bugclone_orchestrator.source_check import source_content_digest

if TYPE_CHECKING:
    from bugclone_orchestrator.workflow.reproduce import DataState, PlanContext, ReproduceWorkflow

log = get_logger("packaging")
CAPSULE_MEDIA_TYPE = "application/vnd.bugclone.capsule+zip"
INPUTS_MEDIA_TYPE = "application/vnd.bugclone.capsule-inputs+json"
UNSCANNED = {"manifest.json", "checksums.sha256", "reports/privacy-report.json"}
APP_SPEC_FILE = "app/resolved-appspec.yaml"
# The note bugclone_adapter_sdk writes into every AppSpec of a bearer-token app, as serialized in the
# capsule YAML. Its variable parts are a service identifier and an enumerated output kind, so no value
# can hide in it; the "auth: ..." prose otherwise trips the key/value credential rule of the gate.
ADAPTER_AUTH_NOTE = re.compile(
    r"'auth: bearer tokens minted at seed time by service ''[a-z][a-z0-9_-]{0,62}'' \(json_account_token_map\)'"
)
ADAPTER_AUTH_NOTE_MASK = "'(adapter token-issue note)'"
MAX_SOURCE_ARCHIVE_BYTES = 256 * 1024 * 1024


def _expected_text(case_expected: dict[str, Any] | None, oracle_id: str) -> str:
    text = (case_expected or {}).get("text") if case_expected else None
    base = f"oracle {oracle_id} reports MATCHED_FAILURE on the minimal synthetic dataset"
    return f"{base}; expected behaviour: {text}"[:4000] if text else base


def _render_tests(spec: Any, limitations: list[str]) -> tuple[str | None, str | None]:
    api: str | None = None
    ui: str | None = None
    try:
        api = render_pytest(spec)
    except Exception as exc:  # typed renderer errors; the capsule stays usable through the oracle
        limitations.append(f"pytest rendering skipped ({type(exc).__name__})")
    try:
        ui = render_playwright(spec)
    except Exception as exc:
        limitations.append(f"playwright rendering skipped ({type(exc).__name__})")
    return api, ui


def capsule_inputs(
    wf: ReproduceWorkflow,
    pc: PlanContext,
    data: DataState,
    summary: VerificationSummary,
    negative: OracleResult | None,
    negative_fixture: Fixture | None,
    replays: list[OracleResult],
    *,
    capsule_id: str,
) -> CapsuleInputs:
    inputs = wf.inputs
    assert inputs is not None and inputs.source is not None
    limitations = list(dict.fromkeys(wf.limitations))
    schema_sql = data.schema_sql or "-- the application manages its own schema\n"
    if data.schema is not None and data.minimal is not None:
        fixture_sql = render_fixture_sql(data.schema, data.minimal)
    else:
        fixture_sql = "-- no dataset: the oracle runs against the application's initial state\n"
    negative_sql = (
        render_fixture_sql(data.schema, negative_fixture)
        if data.schema is not None and negative_fixture is not None
        else None
    )
    api_test, ui_test = _render_tests(pc.oracle.spec, limitations)
    dataset_spec = None
    if data.schema is not None:
        dataset_spec = DatasetSpec(
            dataset_spec_id=data.dataset_spec_id or "unrecorded",
            run_id=wf.run_id,
            schema_hash=data.schema.schema_hash(),
            seed=data.seed,
            generation_mode=inputs.run.data_mode,
            generator_version=data.report.generator_version or f"bugclone-orchestrator/{data.reference_origin}",
            predicates=data.predicates,
            targets=data.targets,
            sensitive_columns=data.sensitive_cols,
            roots=[],
        )
    images = sorted({s.image for s in pc.app.services if s.image})
    report = {
        "schema_version": "bugclone.reproduction-report.v1",
        "case_id": inputs.case_id,
        "run_id": wf.run_id,
        "verdict": summary.verdict.value,
        "verification": summary.model_dump(mode="json"),
        "plan_id": pc.plan.plan_id,
        "oracle_id": pc.oracle.spec.oracle_id,
        "app_spec_hash": pc.app_hash,
        "dataset": wf.dataset_report(data).model_dump(mode="json"),
        "reference_origin": data.reference_origin,
        "negative_control": negative.outcome.value if negative is not None else "NOT_RUN",
        "negative_control_kind": "sequence" if wf.negative_oracle is not None else "dataset",
        **({"fault_proxies": wf.report_extra["fault_proxies"]} if "fault_proxies" in wf.report_extra else {}),
    }
    return CapsuleInputs(
        capsule_id=capsule_id,
        case_id=inputs.case_id,
        run_id=wf.run_id,
        created_at=inputs.run.created_at,
        title=inputs.case_title[:300] or "BugClone reproduction",
        expected_result=_expected_text(inputs.case_expected, pc.oracle.spec.oracle_id),
        tool_version=TOOL_VERSION,
        variant=CapsuleVariant.SOURCE_REFERENCE,
        verdict=summary.verdict,
        source=CapsuleSource(
            kind=inputs.source.kind,
            commit=inputs.source.commit_sha,
            snapshot_sha256=inputs.source.snapshot_sha256,
            source_included=False,
            requires_authorized_checkout=True,
            repo_uri_redacted=inputs.source.repo_uri_redacted,
        ),
        runtime=CapsuleRuntime(
            profile=inputs.run.profile,
            images=images,
            adapter=pc.app.adapter,
            adapter_version=pc.app.adapter_version,
            runner_image=wf.ctx.settings.runner_image,
        ),
        data_mode=inputs.run.data_mode,
        seed=data.seed,
        fixture_hash=data.minimal_hash,
        reference_signature_id=data.signature.signature_id if data.signature else None,
        verification=CapsuleVerification(
            matched_replays=summary.matched_replays,
            total_replays=summary.total_replays,
            negative_control=summary.negative_control,
        ),
        privacy=CapsulePrivacy(gate=ExportGate.PASSED),
        app_spec=pc.app,
        launch_template=wf.launch_manifest,
        source_lock={
            "kind": inputs.source.kind.value,
            "commit": inputs.source.commit_sha,
            "snapshot_sha256": inputs.source.snapshot_sha256,
            "subdir": inputs.source.subdir,
            # lets a replay check a plain source directory (no git metadata) before running anything
            "content_sha256": source_content_digest(pc.checkout.app_dir),
            "repo_uri_redacted": inputs.source.repo_uri_redacted,
            "source_included": False,
            "requires_authorized_checkout": True,
            "app_source": pc.app.source.model_dump(mode="json"),
        },
        schema_sql=schema_sql,
        fixture_sql=fixture_sql,
        dataset_spec=dataset_spec,
        oracle=pc.oracle.spec,
        test_api_py=api_test,
        test_ui_spec_ts=ui_test,
        negative_control_fixture_sql=negative_sql,
        negative_control_files=(
            {NEGATIVE_ORACLE_FILE: wf.negative_oracle.model_dump_json(by_alias=True, exclude_none=True).encode()}
            if wf.negative_oracle is not None and negative_sql is not None
            else {}
        ),
        normalized_reference=data.signature,
        replay_results=[*replays, *([negative] if negative is not None else [])],
        reproduction_report=report,
        privacy_report={"gate": "NOT_RUN", "scope": "provisional"},
        limitations=limitations,
        license_note=inputs.source.license_note,
        extra_files=[
            # FP-14: the decisions of the oracle's fault proxies (bugclone.fault-events.v1)
            ExtraFile(directory="evidence", name=name, content=content, role="evidence")
            for name, content in sorted(wf.fault_event_files.items())
        ],
        portability=capsule_portability(
            app=pc.app,
            app_dir=pc.checkout.app_dir,
            profile=inputs.run.profile,
            runner_image=wf.ctx.settings.runner_image,
            source_kind=inputs.source.kind.value,
            commit=inputs.source.commit_sha,
            snapshot_sha256=inputs.source.snapshot_sha256,
            subdir=inputs.source.subdir,
            with_dataset=data.schema is not None,
            with_negative=negative_sql is not None,
        ),
    )


def _gate_sync(inputs: CapsuleInputs, work: Path, sensitive: list[str]) -> CapsuleInputs:
    from bugclone_privacy import leak_gate

    provisional = work / "provisional"
    build_capsule(out_dir=provisional, inputs=inputs)
    files: dict[str, bytes] = {}
    notes: list[str] = []
    for path in sorted(provisional.rglob("*")):
        if path.is_file():
            rel = path.relative_to(provisional).as_posix()
            if rel in UNSCANNED:
                continue
            data = path.read_bytes()
            if rel == APP_SPEC_FILE:
                data, masked = mask_adapter_notes(data)
                if masked:
                    notes.append(
                        f"{rel}: {masked} adapter-generated token-issue note(s) masked before the scan "
                        "(fixed template with an identifier and an enumerated value; the rest of the file is scanned)"
                    )
            if is_trusted_render(rel, data, inputs.oracle):
                notes.append(
                    f"{rel}: byte-identical deterministic render of tests/oracle.yaml by bugclone_oracle "
                    "(the oracle itself is scanned; the renderer template is not rescanned)"
                )
                continue
            files[rel] = data
    shutil.rmtree(provisional, ignore_errors=True)
    report = leak_gate(files, sensitive_values=sensitive)
    if notes:
        report = report.model_copy(update={"notes": [*report.notes, *notes]})
    return inputs.model_copy(
        update={
            "privacy": CapsulePrivacy(gate=report.gate, scope=report.scope, findings_count=len(report.findings)),
            "privacy_report": report.model_dump(mode="json"),
        }
    )


def _flagged(note: str) -> bool:
    """Whether the privacy scanner flags the note on its own (INTERFACES 7: once the scanner stops
    reading the fixed template as a credential, the note is exported and scanned unmasked)."""
    from bugclone_privacy import scan_text

    return bool(scan_text(note).findings)


def mask_adapter_notes(data: bytes) -> tuple[bytes, int]:
    """Replace the exact adapter token-issue note of an AppSpec YAML (see ``ADAPTER_AUTH_NOTE``),
    only where the privacy scanner would read it as a credential."""
    masked = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal masked
        if not _flagged(match.group(0)):
            return match.group(0)
        masked += 1
        return ADAPTER_AUTH_NOTE_MASK

    text = ADAPTER_AUTH_NOTE.sub(replace, data.decode("utf-8", errors="replace"))
    return (text.encode("utf-8"), masked) if masked else (data, 0)


# ------------------------------------------------------------------------------ experiments and digests
MAX_PACKAGED_EXPERIMENTS = 20
MAX_FAULT_EVENTS_BYTES = 4 * 1024 * 1024
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


def _fault_fingerprint(spec: dict[str, Any]) -> str | None:
    from bugclone_domain.models.faults import FaultProfile

    raw = spec.get("fault") or spec.get("fault_profile")
    if not isinstance(raw, dict):
        return None
    try:
        return FaultProfile.model_validate(raw).fingerprint()
    except ValueError:
        return None


async def packaged_experiments(
    ctx: Any, *, project_id: str, case_id: str, run_id: str
) -> tuple[list[PackagedExperiment], list[str]]:
    """COMPLETED experiments of this reproduction (their result names ``run_id``), newest first, at most
    ``MAX_PACKAGED_EXPERIMENTS``; with the fault-event log of fault-injection experiments. The returned
    notes are capsule limitations for experiments that could not be packaged."""
    from sqlalchemy import select

    from bugclone_api.db.models import Artifact, Experiment
    from bugclone_domain.models.platform import ExperimentResult

    notes: list[str] = []
    out: list[PackagedExperiment] = []
    async with ctx.database.session() as session:
        rows = (
            await session.execute(
                select(Experiment.id, Experiment.kind, Experiment.spec, Experiment.result)
                .where(Experiment.case_id == case_id, Experiment.status == RunStatus.COMPLETED)
                .order_by(Experiment.created_at.desc(), Experiment.id.desc())
            )
        ).all()
        for experiment_id, kind, spec, raw in rows:
            if not raw or run_id not in (raw.get("run_ids") or []):
                continue
            if len(out) >= MAX_PACKAGED_EXPERIMENTS:
                notes.append(f"only the {MAX_PACKAGED_EXPERIMENTS} newest experiments of this run are packaged")
                break
            try:
                result = ExperimentResult.model_validate(raw)
            except ValueError:
                notes.append(f"experiment {experiment_id} not packaged: its stored result is not a valid result")
                continue
            events: bytes | None = None
            if result.fault_events_artifact_id:
                stored = await session.get(Artifact, result.fault_events_artifact_id)
                if stored is None or stored.project_id != project_id or stored.bytes > MAX_FAULT_EVENTS_BYTES:
                    notes.append(f"experiment {experiment_id}: fault-event log not packaged (missing or too large)")
                else:
                    events = await ctx.artifacts.read_bytes(artifact_service.to_ref(stored))
            summary = ExperimentSummary(
                experiment_id=experiment_id,
                kind=result.kind,
                strict_verdict=result.strict_verdict,
                match_count=result.match_count,
                sample_count=result.sample_count,
                confidence_interval=result.confidence_interval,
                profile_fingerprint=result.profile_fingerprint or "unrecorded",
                fault_profile_fingerprint=_fault_fingerprint(spec or {}) if kind == "fault_injection" else None,
                variants=result.variants,
            )
            out.append(PackagedExperiment(summary=summary, result=result.model_dump(mode="json"), fault_events=events))
    return out, notes


async def _call(fn: Any, *args: Any) -> Any:
    value = fn(*args)
    return await value if asyncio.iscoroutine(value) else value


async def pin_image_digests(runner: Any, inputs: CapsuleInputs) -> tuple[CapsuleInputs, list[str]]:
    """Record the local digest of every tag-referenced image (INTERFACES 5): the portability document
    gets the digest of each tag image, and ``runtime.images`` pins a tag to its repository digest
    (``name@sha256:...``) when the runner reports one. Uses ``DockerRunner.image_digest`` /
    ``image_present`` only when the runner offers them; otherwise the capsule states that its tag
    images are not digest-pinned."""
    image_digest = getattr(runner, "image_digest", None)
    image_present = getattr(runner, "image_present", None)
    if image_digest is None:
        return inputs, ["image digests not recorded: the runner offers no image_digest (tag images stay tag-pinned)"]
    notes: list[str] = []
    resolved: dict[str, str] = {}
    pinned: dict[str, str] = {}
    refs = {img.ref for img in (inputs.portability.images if inputs.portability else []) if img.origin == "tag"}
    refs |= {ref for ref in inputs.runtime.images if "@sha256:" not in ref}
    for ref in sorted(r for r in refs if r):
        if image_present is not None and not await _call(image_present, ref):
            notes.append(f"image {ref} is not present on the packaging host: its digest is not recorded")
            continue
        value = await _call(image_digest, ref)
        match = _SHA256.search(value or "")
        if match is None:
            notes.append(f"image {ref}: no local digest, the capsule keeps the tag reference")
            continue
        resolved[ref] = match.group(0)
        if "@sha256:" in (value or ""):
            pinned[ref] = f"{ref.split('@', 1)[0]}@{match.group(0)}"
    update: dict[str, Any] = {}
    if inputs.portability is not None and resolved:
        images = [
            img.model_copy(update={"digest": resolved[img.ref]})
            if img.origin == "tag" and img.ref in resolved and img.digest is None
            else img
            for img in inputs.portability.images
        ]
        update["portability"] = inputs.portability.model_copy(update={"images": images})
    if pinned:
        update["runtime"] = inputs.runtime.model_copy(
            update={"images": sorted({pinned.get(ref, ref) for ref in inputs.runtime.images})}
        )
    return (inputs.model_copy(update=update) if update else inputs), notes


GENERATED_TESTS = {"tests/test_api.py": render_pytest, "tests/test_ui.spec.ts": render_playwright}


def is_trusted_render(rel: str, data: bytes, oracle: Any) -> bool:
    """Generated test code is skipped by the leak gate only when it is exactly what the oracle
    renderer produces for the capsule's own (scanned) oracle: its credential-handling template
    (reading tokens and DSNs from the environment at test time) otherwise trips field-name rules."""
    renderer = GENERATED_TESTS.get(rel)
    if renderer is None:
        return False
    try:
        expected = renderer(oracle)
    except Exception:
        return False
    return expected is not None and expected.encode("utf-8") == data


def _build_sync(inputs: CapsuleInputs, work: Path, home: Path) -> tuple[CapsuleManifest, bytes]:
    out_dir = work / "capsule"
    manifest = build_capsule(out_dir=out_dir, inputs=inputs, signing=signing_key(home))
    bcz = work / f"{inputs.capsule_id}.bcz"
    write_bcz(out_dir, bcz)
    return manifest, bcz.read_bytes()


def privacy_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    """Counts by finding kind and the affected files (locations only; values are never reported)."""
    if not report:
        return {}
    files = sorted({str(f.get("location", "")).split(":", 1)[0] for f in report.get("findings", [])})
    return {"counts_by_kind": dict(report.get("counts_by_kind") or {}), "files": files[:50]}


async def gate_inputs(ctx: Any, inputs: CapsuleInputs, *, sensitive: list[str]) -> CapsuleInputs:
    work = ctx.home / "tmp" / f"capsule-{new_id()}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        return await asyncio.to_thread(_gate_sync, inputs, work, sensitive)
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def build_and_store(
    ctx: Any, *, project_id: str, capsule_id: str, inputs: CapsuleInputs, principal_id: str
) -> dict[str, Any]:
    """Build the signed capsule, store the ``.bcz`` and record it (requests EXPORT_CAPSULE approval)."""
    work = ctx.home / "tmp" / f"capsule-{new_id()}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        manifest, blob = await asyncio.to_thread(_build_sync, inputs, work, ctx.home)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ttl = int(ctx.config.approval_ttl_s or ctx.settings.approval_ttl_seconds)
    async with ctx.database.transaction() as session:
        artifact = await artifact_service.store_internal(
            session,
            ports=ctx.get_ports(),
            project_id=project_id,
            data=blob,
            media_type=CAPSULE_MEDIA_TYPE,
            classification=DataClassification.PROJECT_SANITIZED,
            role=ArtifactRole.CAPSULE,
            created_by=principal_id,
            original_name=f"{capsule_id}.bcz",
        )
        await capsule_service.record_built(
            session,
            capsule_id=capsule_id,
            manifest=manifest,
            artifact_id=artifact.id,
            export_gate=inputs.privacy.gate,
            requested_by=principal_id,
            approval_ttl_seconds=ttl,
        )
        artifact_id = artifact.id
    log.info("capsule built", extra={"capsule_id": capsule_id, "gate": inputs.privacy.gate.value})
    return {"artifact_id": artifact_id, "manifest_hash": manifest.manifest_hash()}


async def store_inputs(ctx: Any, *, project_id: str, inputs: CapsuleInputs, principal_id: str) -> str:
    blob = inputs.model_dump_json(by_alias=True).encode("utf-8")
    async with ctx.database.transaction() as session:
        artifact = await artifact_service.store_internal(
            session,
            ports=ctx.get_ports(),
            project_id=project_id,
            data=blob,
            media_type=INPUTS_MEDIA_TYPE,
            classification=DataClassification.PROJECT_SANITIZED,
            role=ArtifactRole.SPEC,
            created_by=principal_id,
            original_name="capsule-inputs.json",
        )
        return str(artifact.id)


async def ensure_capsule_row(
    ctx: Any, *, project_id: str, case_id: str, run_id: str, principal_id: str, variant: CapsuleVariant
) -> str:
    """The run's own capsule (idempotency key ``auto:<run_id>``), created without an outbox message."""
    from sqlalchemy import select

    key = f"auto:{run_id}"
    async with ctx.database.transaction() as session:
        existing = (
            await session.execute(
                select(Capsule).where(Capsule.project_id == project_id, Capsule.idempotency_key == key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return str(existing.id)
        capsule = Capsule(
            id=new_id(),
            project_id=project_id,
            case_id=case_id,
            run_id=run_id,
            variant=variant,
            include_source=variant == CapsuleVariant.SOURCE_INCLUDED,
            verification_state=CapsuleVerificationState.PENDING,
            export_gate=ExportGate.NOT_RUN,
            idempotency_key=key,
            request_hash=content_hash({"run_id": run_id, "variant": variant.value, "auto": True}),
            created_by=principal_id,
        )
        session.add(capsule)
        await session.flush()
        return str(capsule.id)


def source_archive(app_dir: Path, *, max_bytes: int = MAX_SOURCE_ARCHIVE_BYTES) -> bytes:
    """Deterministic ``tar.gz`` of the regular files of a snapshot (SOURCE_INCLUDED capsules)."""
    import gzip

    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        total = 0
        for path in sorted(app_dir.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(app_dir).as_posix()
            if rel.startswith((".git/", ".bugclone/")):
                continue
            data = path.read_bytes()
            total += len(data)
            if total > max_bytes:
                raise ValueError("source archive exceeds the capsule size limit")
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


async def package_run(
    wf: ReproduceWorkflow,
    pc: PlanContext,
    data: DataState,
    summary: VerificationSummary,
    negative: OracleResult | None,
) -> str | None:
    """Package the run's capsule. Returns the capsule id, or ``None`` when the leak gate blocked it."""
    inputs = wf.inputs
    assert inputs is not None and wf.principal_id is not None
    principal = wf.principal_id
    capsule_id = await ensure_capsule_row(
        wf.ctx,
        project_id=inputs.project_id,
        case_id=inputs.case_id,
        run_id=wf.run_id,
        principal_id=principal,
        variant=CapsuleVariant.SOURCE_REFERENCE,
    )
    draft = capsule_inputs(wf, pc, data, summary, negative, wf.negative_fixture, wf.replays, capsule_id=capsule_id)
    sensitive = data.forbidden if data.reference_real else []

    async def gate_and_store_inputs() -> dict[str, Any]:
        gated = await gate_inputs(wf.ctx, draft, sensitive=sensitive)
        inputs_artifact = await store_inputs(wf.ctx, project_id=inputs.project_id, inputs=gated, principal_id=principal)
        return {
            "gate": gated.privacy.gate.value,
            "inputs_artifact_id": inputs_artifact,
            "inputs": gated.model_dump(mode="json"),
        }

    gated_receipt = await wf.ctx.activity(wf.run_id, f"package:gate:{capsule_id}", gate_and_store_inputs)
    gated = CapsuleInputs.model_validate(gated_receipt["inputs"])
    wf.report_extra["capsule_inputs_artifact_id"] = gated_receipt["inputs_artifact_id"]
    wf.report_extra["export_gate"] = gated.privacy.gate.value
    wf.export_gate = gated.privacy.gate
    if gated.privacy.gate == ExportGate.BLOCKED:
        wf.report_extra["privacy_findings"] = privacy_summary(gated.privacy_report)
        wf.limitations.append("the privacy leak gate blocked the capsule; nothing was packaged for export")
        return None

    async def build() -> dict[str, Any]:
        return await build_and_store(
            wf.ctx, project_id=inputs.project_id, capsule_id=capsule_id, inputs=gated, principal_id=principal
        )

    built = await wf.ctx.activity(wf.run_id, f"package:capsule:{capsule_id}", build)
    wf.report_extra["capsule_artifact_id"] = built["artifact_id"]
    wf.report_extra["capsule_manifest_hash"] = built["manifest_hash"]
    await wf.handle.checkpoint()
    return capsule_id
