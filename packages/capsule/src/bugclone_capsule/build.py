# SPDX-License-Identifier: Apache-2.0
"""Write the capsule directory layout (§11.1) with ``manifest.json`` and ``checksums.sha256``."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from bugclone_capsule import layout
from bugclone_capsule._serialize import json_bytes, load_yaml, render_checksums, sha256_hex, text_bytes, yaml_bytes
from bugclone_capsule.layout import FileRole, path_problem
from bugclone_capsule.models import CapsuleInputs, CapsuleSigningKey, PackagedExperiment
from bugclone_capsule.policy import claims_problem, launch_template_findings
from bugclone_capsule.portability import PORTABILITY_FILE, resolve_files
from bugclone_capsule.readme import derived_limitations, render_limitations, render_readme
from bugclone_capsule.signing import sign_manifest
from bugclone_domain.enums import CapsuleVariant, ExportGate
from bugclone_domain.errors import ConflictError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.app import LaunchManifest
from bugclone_domain.models.capsule import (
    CapsuleFile,
    CapsuleManifest,
    CapsulePortability,
    CapsuleRuntime,
    ExperimentSummary,
)


@dataclass(frozen=True)
class _Entry:
    path: str
    data: bytes
    role: FileRole
    executable: bool


def _launch_template_bytes(value: LaunchManifest | dict[str, Any] | str) -> bytes:
    data = text_bytes(value) if isinstance(value, str) else yaml_bytes(value)
    try:
        parsed = load_yaml(data)
    except yaml.YAMLError as exc:
        raise ValidationFailedError("launch template is not valid alias-free YAML") from exc
    if not isinstance(parsed, dict):
        raise ValidationFailedError("launch template must be a YAML mapping")
    findings = launch_template_findings(parsed)
    if findings:
        raise PolicyDeniedError("launch template contains forbidden settings", details={"locations": findings})
    return data


def _source_lock(inputs: CapsuleInputs) -> dict[str, Any]:
    if inputs.source_lock is not None:
        return inputs.source_lock
    src = inputs.source
    return {
        "kind": src.kind.value,
        "commit": src.commit,
        "snapshot_sha256": src.snapshot_sha256,
        "repo_uri_redacted": src.repo_uri_redacted,
        "source_included": src.source_included,
        "requires_authorized_checkout": src.requires_authorized_checkout,
        "app_source": inputs.app_spec.source.model_dump(mode="json"),
    }


def _check_consistency(inputs: CapsuleInputs) -> None:
    if inputs.privacy.gate in (ExportGate.BLOCKED, ExportGate.NOT_RUN):
        raise PolicyDeniedError(
            f"capsule export refused: privacy gate is {inputs.privacy.gate.value}",
            details={"gate": inputs.privacy.gate.value},
        )
    claim = claims_problem(inputs.verdict, inputs.verification)
    if claim is not None:
        raise ValidationFailedError(f"inconsistent capsule claims: {claim}")
    included = inputs.variant == CapsuleVariant.SOURCE_INCLUDED
    if inputs.source.source_included != included:
        raise ValidationFailedError("source.source_included does not match the capsule variant")
    if included and inputs.source_archive is None:
        raise ValidationFailedError("SOURCE_INCLUDED capsules require a source archive")
    if not included:
        if inputs.source_archive is not None:
            raise ValidationFailedError("SOURCE_REFERENCE capsules must not contain source code")
        if not (inputs.source.commit or inputs.source.snapshot_sha256):
            raise ValidationFailedError("SOURCE_REFERENCE capsules need a source commit or snapshot hash")
    lock = _source_lock(inputs)
    for key in ("commit", "snapshot_sha256"):
        expected = getattr(inputs.source, key)
        if expected is not None and lock.get(key) not in (None, expected):
            raise ValidationFailedError(f"source lock {key} does not match the manifest source")


def _runtime(inputs: CapsuleInputs) -> CapsuleRuntime:
    """The manifest runtime; the portability document's support profiles fill an empty list."""
    runtime = inputs.runtime
    doc = inputs.portability
    if doc is None:
        return runtime
    if runtime.support_profile_ids and sorted(runtime.support_profile_ids) != sorted(doc.support_profile_ids):
        raise ValidationFailedError("runtime.support_profile_ids contradict the portability document")
    if runtime.profile != doc.run_profile:
        raise ValidationFailedError("the runtime profile contradicts the portability document")
    return runtime.model_copy(update={"support_profile_ids": list(doc.support_profile_ids)})


def experiment_paths(experiment: PackagedExperiment) -> tuple[str, str | None]:
    """Capsule paths of an experiment's result and (when present) its fault-event log."""
    base = layout.EXPERIMENTS_DIR + experiment.summary.experiment_id
    return f"{base}.json", (f"{base}.fault-events.json" if experiment.fault_events is not None else None)


def _experiment_summaries(inputs: CapsuleInputs) -> list[ExperimentSummary]:
    out: list[ExperimentSummary] = []
    for experiment in inputs.experiments:
        result_path, events_path = experiment_paths(experiment)
        out.append(experiment.summary.model_copy(update={"result_path": result_path, "fault_events_path": events_path}))
    return out


def _collect(inputs: CapsuleInputs, limitations: list[str]) -> list[_Entry]:
    entries: list[_Entry] = []

    def add(path: str, data: bytes, role: FileRole, executable: bool = False) -> None:
        problem = path_problem(path)
        if problem is not None:
            raise ValidationFailedError(f"unsafe capsule path {path!r}: {problem}")
        if executable and not layout.executable_allowed(path):
            raise ValidationFailedError(f"{path!r} may not be marked executable")
        entries.append(_Entry(path, data, role, executable))

    add(layout.README, text_bytes(render_readme(inputs, limitations)), "readme")
    add(layout.APP_SPEC, yaml_bytes(inputs.app_spec), "app_spec")
    add(layout.LAUNCH_TEMPLATE, _launch_template_bytes(inputs.launch_template), "launch_template", True)
    add(layout.SOURCE_LOCK, json_bytes(_source_lock(inputs)), "source_lock")
    if inputs.source_archive is not None:
        add(layout.SOURCE_ARCHIVE, inputs.source_archive, "source_archive")
    if inputs.device_target is not None:
        add(layout.DEVICE_TARGET, json_bytes(inputs.device_target), "other")
    add(layout.SCHEMA_SQL, text_bytes(inputs.schema_sql), "schema", True)
    add(layout.FIXTURE_SQL, text_bytes(inputs.fixture_sql), "fixture", True)
    if inputs.dataset_spec is not None:
        add(layout.DATASET_SPEC, json_bytes(inputs.dataset_spec), "dataset_spec")
    add(layout.ORACLE, yaml_bytes(inputs.oracle), "oracle")
    if inputs.test_api_py is not None:
        add(layout.TEST_API, text_bytes(inputs.test_api_py), "test", True)
    if inputs.test_ui_spec_ts is not None:
        add(layout.TEST_UI, text_bytes(inputs.test_ui_spec_ts), "test", True)
    if inputs.negative_control_fixture_sql is not None:
        add(layout.NEGATIVE_FIXTURE, text_bytes(inputs.negative_control_fixture_sql), "negative_fixture", True)
    for name, data in sorted(inputs.negative_control_files.items()):
        path = layout.NEGATIVE_DIR + name
        if path == layout.NEGATIVE_FIXTURE and inputs.negative_control_fixture_sql is not None:
            raise ValidationFailedError("negative control fixture given twice")
        add(path, data, "negative_fixture" if name.endswith(".sql") else "test", True)
    if inputs.normalized_reference is not None:
        add(layout.NORMALIZED_REFERENCE, json_bytes(inputs.normalized_reference), "evidence")
    if inputs.replay_results:
        add(layout.REPLAY_RESULTS, json_bytes(inputs.replay_results), "evidence")
    for name, data in sorted(inputs.sanitized_screenshots.items()):
        add(layout.SCREENSHOTS_DIR + name, data, "evidence")
    add(layout.REPRODUCTION_REPORT, json_bytes(inputs.reproduction_report), "report")
    add(layout.PRIVACY_REPORT, json_bytes(inputs.privacy_report), "report")
    add(layout.LIMITATIONS, text_bytes(render_limitations(limitations)), "limitations")
    for extra in inputs.extra_files:
        add(f"{extra.directory}/{extra.name}", extra.content, extra.role, extra.executable)
    for experiment in inputs.experiments:
        result_path, events_path = experiment_paths(experiment)
        add(result_path, json_bytes(experiment.result), "evidence")
        if events_path is not None and experiment.fault_events is not None:
            add(events_path, experiment.fault_events, "evidence")
    if inputs.portability is not None:
        document = resolve_files(inputs.portability, {e.path: e.data for e in entries})
        add(PORTABILITY_FILE, json_bytes(document), "other")

    seen: set[str] = set()
    for entry in entries:
        key = entry.path.lower()
        if key in seen:
            raise ValidationFailedError(f"duplicate capsule path {entry.path!r}")
        seen.add(key)
    return sorted(entries, key=lambda e: e.path)


def _prepare_out_dir(out_dir: Path) -> None:
    if out_dir.is_symlink():
        raise ValidationFailedError("capsule output directory must not be a symlink")
    if out_dir.exists():
        if not out_dir.is_dir():
            raise ConflictError("capsule output path exists and is not a directory")
        if any(out_dir.iterdir()):
            raise ConflictError("capsule output directory is not empty")
    out_dir.mkdir(parents=True, exist_ok=True)


def _write(out_dir: Path, rel: str, data: bytes) -> None:
    target = out_dir.joinpath(*rel.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(target, 0o600)  # capsule content stays private to the building user; .bcz modes are fixed


def manifest_bytes(manifest: CapsuleManifest) -> bytes:
    return json_bytes(manifest.model_dump(mode="json"))


def build_capsule(*, out_dir: Path, inputs: CapsuleInputs, signing: CapsuleSigningKey | None = None) -> CapsuleManifest:
    """Write the §11.1 directory layout into ``out_dir`` (must be absent or empty).

    Output is deterministic: identical inputs give byte-identical files, so
    :func:`bugclone_capsule.write_bcz` yields an identical archive hash. Raises
    ``PolicyDeniedError`` when the privacy gate is BLOCKED/NOT_RUN and ``ValidationFailedError``
    for inconsistent variants, unsafe paths or a payload above ``inputs.max_payload_bytes``.
    """
    _check_consistency(inputs)
    limitations = derived_limitations(inputs)
    entries = _collect(inputs, limitations)
    payload = sum(len(e.data) for e in entries if e.role != "source_archive")
    if payload > inputs.max_payload_bytes:
        raise ValidationFailedError(
            "capsule payload exceeds the configured cap",
            details={"payload_bytes": payload, "max_payload_bytes": inputs.max_payload_bytes},
        )

    files = [
        CapsuleFile(path=e.path, sha256=sha256_hex(e.data), bytes=len(e.data), executable=e.executable, role=e.role)
        for e in entries
    ]
    by_path = {e.path: e for e in entries}
    portability = by_path.get(PORTABILITY_FILE)
    manifest = CapsuleManifest(
        capsule_id=inputs.capsule_id,
        case_id=inputs.case_id,
        run_id=inputs.run_id,
        created_at=inputs.created_at,
        tool_version=inputs.tool_version,
        capsule_variant=inputs.variant,
        verdict=inputs.verdict,
        source=inputs.source,
        runtime=_runtime(inputs),
        oracle_version=inputs.oracle_version,
        oracle_sha256=inputs.oracle.spec_hash(),
        reference_signature_id=inputs.reference_signature_id,
        data_mode=inputs.data_mode,
        seed=inputs.seed,
        fixture_hash=inputs.fixture_hash,
        verification=inputs.verification,
        privacy=inputs.privacy,
        files=files,
        limitations=limitations,
        entrypoints={"inspect": "bugclone capsule inspect <capsule>", "replay": "bugclone replay <capsule>"},
        portability=(
            CapsulePortability.model_validate(json.loads(portability.data)) if portability is not None else None
        ),
        negative_control_oracle_path=layout.NEGATIVE_ORACLE if layout.NEGATIVE_ORACLE in by_path else None,
        experiments=_experiment_summaries(inputs),
    )
    if signing is not None:
        manifest = sign_manifest(manifest, signing.private_key_pem, signing.key_id)

    _prepare_out_dir(out_dir)
    for entry in entries:
        _write(out_dir, entry.path, entry.data)
    _finalize(out_dir, manifest, {e.path: sha256_hex(e.data) for e in entries})
    return manifest


def _finalize(out_dir: Path, manifest: CapsuleManifest, file_digests: dict[str, str]) -> None:
    mbytes = manifest_bytes(manifest)
    _write(out_dir, layout.MANIFEST, mbytes)
    checksums = dict(file_digests)
    checksums[layout.MANIFEST] = sha256_hex(mbytes)
    _write(out_dir, layout.CHECKSUMS, render_checksums(checksums))


def sign_capsule_dir(capsule_dir: Path, private_key_pem: bytes, key_id: str) -> CapsuleManifest:
    """Sign (or re-sign) an existing capsule directory in place.

    The directory is fully verified first; ``manifest.json`` and ``checksums.sha256`` are rewritten.
    The manifest hash does not change because it excludes the signature.
    """
    from bugclone_capsule.inspection import inspect_capsule

    report = inspect_capsule(capsule_dir)
    if not report.valid or report.manifest is None:
        codes = sorted({i.code for i in report.errors})
        raise ValidationFailedError("capsule failed verification; refusing to sign", details={"issues": codes})
    signed = sign_manifest(report.manifest, private_key_pem, key_id)
    digests = {f.path: f.sha256 for f in signed.files}
    _finalize(capsule_dir, signed, digests)
    return signed


def read_manifest_file(capsule_dir: Path) -> CapsuleManifest:
    """Parse ``manifest.json`` of a capsule directory (no integrity checks; use inspect for that)."""
    raw = (capsule_dir / layout.MANIFEST).read_bytes()
    return CapsuleManifest.model_validate(json.loads(raw.decode("utf-8")))
