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
from bugclone_capsule import CapsuleInputs, build_capsule, write_bcz
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ArtifactRole,
    CapsuleVariant,
    CapsuleVerificationState,
    DataClassification,
    ExportGate,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.capsule import (
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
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


def mask_adapter_notes(data: bytes) -> tuple[bytes, int]:
    """Replace the exact adapter token-issue note of an AppSpec YAML (see ``ADAPTER_AUTH_NOTE``)."""
    text, count = ADAPTER_AUTH_NOTE.subn(ADAPTER_AUTH_NOTE_MASK, data.decode("utf-8", errors="replace"))
    return (text.encode("utf-8"), count) if count else (data, 0)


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
