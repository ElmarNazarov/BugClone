# SPDX-License-Identifier: Apache-2.0
"""Inspect, verify and safely extract capsules without executing any of their content (T-16, TH-06, TH-12).

``inspect_capsule`` reports integrity and compatibility issues; ``verify_capsule`` adds signature and
expected-manifest-hash checks; ``extract_capsule`` refuses anything that does not verify and re-checks
every hash while writing, so a capsule swapped between verification and extraction is rejected too.
"""

from __future__ import annotations

import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from bugclone_capsule import layout
from bugclone_capsule._serialize import ChecksumParseError, load_yaml, parse_checksums
from bugclone_capsule.archive import CapsuleReadError, DirCapsuleReader, ZipCapsuleReader, file_sha256
from bugclone_capsule.models import CapsuleFileStatus, CapsuleInspection, CapsuleIssue, CapsuleLimits
from bugclone_capsule.policy import claims_problem, launch_template_findings
from bugclone_capsule.portability import PORTABILITY_FILE, PortabilityDocument
from bugclone_capsule.signing import verify_signature
from bugclone_domain.enums import CapsuleVariant, ExportGate, RunProfile
from bugclone_domain.errors import ConflictError, IntegrityError, ValidationFailedError
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.version import CAPSULE_SCHEMA, TOOL_VERSION

Reader = ZipCapsuleReader | DirCapsuleReader

#: Paths that the safe runner executes or loads into the sandbox; they must be flagged executable.
_EXPECTED_EXECUTABLE = (layout.LAUNCH_TEMPLATE, layout.SCHEMA_SQL, layout.FIXTURE_SQL, layout.TEST_API, layout.TEST_UI)


def _err(code: str, message: str, path: str | None = None) -> CapsuleIssue:
    return CapsuleIssue(code=code, severity="error", path=path, message=message)


def _warn(code: str, message: str, path: str | None = None) -> CapsuleIssue:
    return CapsuleIssue(code=code, severity="warning", path=path, message=message)


def _validation_summary(exc: ValidationError) -> str:
    """Field locations and messages only; never the offending input values."""
    parts = []
    for item in exc.errors(include_input=False, include_url=False)[:5]:
        loc = ".".join(str(p) for p in item.get("loc", ()))
        parts.append(f"{loc}: {item.get('msg', 'invalid')}")
    more = len(exc.errors()) - 5
    return "; ".join(parts) + (f" (+{more} more)" if more > 0 else "")


def _major(version: str) -> int | None:
    head = version.split(".", 1)[0]
    return int(head) if head.isdigit() else None


# ------------------------------------------------------------------------------ analysis
def _analyze(reader: Reader, report: dict[str, Any], limits: CapsuleLimits) -> None:
    issues: list[CapsuleIssue] = report["issues"]
    scan = reader.scan()
    issues.extend(scan.issues)
    report["entry_count"] = scan.entry_count
    names = set(scan.names)

    if layout.MANIFEST not in names:
        issues.append(_err("MISSING_MANIFEST", "manifest.json is missing", layout.MANIFEST))
        return

    # ---- manifest
    manifest: CapsuleManifest | None = None
    try:
        raw = json.loads(reader.read(layout.MANIFEST, limits.max_document_bytes).decode("utf-8"))
    except CapsuleReadError as exc:
        issues.append(_err(exc.code, exc.message, layout.MANIFEST))
        return
    except (UnicodeDecodeError, json.JSONDecodeError):
        issues.append(_err("MANIFEST_INVALID", "manifest.json is not valid UTF-8 JSON", layout.MANIFEST))
        return
    if not isinstance(raw, dict):
        issues.append(_err("MANIFEST_INVALID", "manifest.json must be a JSON object", layout.MANIFEST))
        return
    schema_version = raw.get("schema_version")
    if schema_version != CAPSULE_SCHEMA:
        issues.append(
            _err(
                "UNSUPPORTED_SCHEMA_VERSION",
                f"unsupported capsule schema version (supported: {CAPSULE_SCHEMA})",
                layout.MANIFEST,
            )
        )
        return
    try:
        manifest = CapsuleManifest.model_validate(raw)
    except ValidationError as exc:
        issues.append(_err("MANIFEST_INVALID", _validation_summary(exc), layout.MANIFEST))
        return
    report["manifest"] = manifest
    report["manifest_hash"] = manifest.manifest_hash()
    report["capsule_id"] = manifest.capsule_id
    report["case_id"] = manifest.case_id
    report["run_id"] = manifest.run_id
    report["variant"] = manifest.capsule_variant
    report["verdict"] = manifest.verdict
    report["limitations"] = list(manifest.limitations)
    if manifest.signature is not None:
        report["signed"] = True
        report["signature_key_id"] = manifest.signature.key_id

    # ---- actual file digests
    actual: dict[str, tuple[str, int]] = {}
    for name in sorted(names):
        try:
            actual[name] = reader.digest(name)
        except CapsuleReadError as exc:
            issues.append(_err(exc.code, exc.message, name))
    report["total_bytes"] = sum(size for _, size in actual.values())

    # ---- manifest file list vs actual content
    listed: dict[str, Any] = {}
    folded: set[str] = set()
    statuses: list[CapsuleFileStatus] = []
    for entry in manifest.files:
        if entry.path.casefold() in folded:
            issues.append(_err("DUPLICATE_MANIFEST_ENTRY", "file listed twice in the manifest", entry.path))
            continue
        folded.add(entry.path.casefold())
        listed[entry.path] = entry
        problem = layout.path_problem(entry.path)
        if problem is not None or entry.path in (layout.MANIFEST, layout.CHECKSUMS):
            issues.append(_err("UNSAFE_PATH", problem or "reserved path listed as payload", entry.path))
            continue
        got = actual.get(entry.path)
        if got is None:
            status = "missing"
            if entry.path not in names:  # unreadable entries already carry their own issue
                issues.append(_err("MISSING_FILE", "listed file is absent", entry.path))
        elif got[1] != entry.bytes:
            status = "size_mismatch"
            issues.append(_err("SIZE_MISMATCH", "file size differs from the manifest", entry.path))
        elif got[0] != entry.sha256:
            status = "hash_mismatch"
            issues.append(_err("HASH_MISMATCH", "file content differs from the manifest hash", entry.path))
        else:
            status = "ok"
        statuses.append(
            CapsuleFileStatus(
                path=entry.path,
                role=entry.role,
                bytes=entry.bytes,
                sha256=got[0] if got else None,
                executable=entry.executable,
                status=status,  # type: ignore[arg-type]
            )
        )
        if entry.executable and not layout.executable_allowed(entry.path):
            issues.append(_err("UNSUPPORTED_EXECUTABLE", "file may not be marked executable", entry.path))
    for name, (digest, size) in sorted(actual.items()):
        if name in (layout.MANIFEST, layout.CHECKSUMS):
            role = "manifest_doc" if name == layout.MANIFEST else "checksums"
            statuses.append(CapsuleFileStatus(path=name, role=role, bytes=size, sha256=digest, status="ok"))
        elif name not in listed:
            issues.append(_err("UNLISTED_FILE", "file is not listed in the manifest", name))
            statuses.append(
                CapsuleFileStatus(
                    path=name, role=layout.default_role(name), bytes=size, sha256=digest, status="unlisted"
                )
            )
    report["files"] = sorted(statuses, key=lambda s: s.path)
    report["executable_files"] = sorted(e.path for e in listed.values() if e.executable)
    report["payload_bytes"] = sum(e.bytes for e in listed.values() if e.role != "source_archive")

    for path in _EXPECTED_EXECUTABLE:
        entry = listed.get(path)
        if entry is not None and not entry.executable:
            issues.append(_warn("EXECUTABLE_FLAG_MISSING", "sandbox-executed file is not flagged executable", path))

    # ---- checksums.sha256
    if layout.CHECKSUMS not in names:
        issues.append(_err("MISSING_CHECKSUMS", "checksums.sha256 is missing", layout.CHECKSUMS))
    else:
        try:
            sums = parse_checksums(reader.read(layout.CHECKSUMS, limits.max_document_bytes))
        except CapsuleReadError as exc:
            issues.append(_err(exc.code, exc.message, layout.CHECKSUMS))
        except ChecksumParseError as exc:
            issues.append(_err("CHECKSUMS_INVALID", str(exc), layout.CHECKSUMS))
        else:
            expected_paths = set(listed) | {layout.MANIFEST}
            if set(sums) != expected_paths:
                issues.append(
                    _err("CHECKSUMS_INCONSISTENT", "checksums.sha256 does not list exactly the capsule files")
                )
            for path, digest in sorted(sums.items()):
                got = actual.get(path)
                if got is not None and got[0] != digest:
                    issues.append(_err("CHECKSUM_MISMATCH", "file differs from checksums.sha256", path))

    # ---- required layout
    for path in layout.REQUIRED_FILES:
        if path not in listed:
            issues.append(_err("MISSING_REQUIRED_FILE", "required capsule file is missing", path))

    # ---- oracle hash
    if layout.ORACLE in names:
        try:
            oracle_doc = load_yaml(reader.read(layout.ORACLE, limits.max_document_bytes))
            oracle = OracleSpec.model_validate(oracle_doc)
        except CapsuleReadError as exc:
            issues.append(_err(exc.code, exc.message, layout.ORACLE))
        except (yaml.YAMLError, UnicodeDecodeError):
            issues.append(_err("ORACLE_INVALID", "oracle.yaml is not valid alias-free YAML", layout.ORACLE))
        except ValidationError as exc:
            issues.append(_err("ORACLE_INVALID", _validation_summary(exc), layout.ORACLE))
        else:
            if oracle.spec_hash() != manifest.oracle_sha256:
                issues.append(
                    _err("ORACLE_HASH_MISMATCH", "oracle does not match manifest.oracle_sha256", layout.ORACLE)
                )

    # ---- source lock and variant
    _check_source(reader, manifest, names, listed, issues, report, limits)

    # ---- launch template
    if layout.LAUNCH_TEMPLATE in names:
        try:
            template = load_yaml(reader.read(layout.LAUNCH_TEMPLATE, limits.max_document_bytes))
        except CapsuleReadError as exc:
            issues.append(_err(exc.code, exc.message, layout.LAUNCH_TEMPLATE))
        except (yaml.YAMLError, UnicodeDecodeError):
            issues.append(_err("LAUNCH_TEMPLATE_INVALID", "launch template is not valid YAML", layout.LAUNCH_TEMPLATE))
        else:
            if not isinstance(template, dict):
                issues.append(
                    _err("LAUNCH_TEMPLATE_INVALID", "launch template must be a mapping", layout.LAUNCH_TEMPLATE)
                )
            else:
                for loc in launch_template_findings(template):
                    issues.append(
                        _err("UNSAFE_LAUNCH_TEMPLATE", f"forbidden launch setting at {loc}", layout.LAUNCH_TEMPLATE)
                    )

    # ---- runtime, privacy, claims, versions, size
    requirements: list[str] = report["requirements"]
    if PORTABILITY_FILE in names:
        _check_portability(reader, manifest, actual, issues, requirements, limits)
    elif manifest.portability is not None:
        issues.append(_err("PORTABILITY_MISSING_FILE", "manifest.portability without its document", PORTABILITY_FILE))
    if manifest.experiments:
        requirements.append(
            "Packaged experiments: " + ", ".join(f"{e.kind}:{e.strict_verdict}" for e in manifest.experiments[:20])
        )
    profile = manifest.runtime.profile
    if profile == RunProfile.HARDENED:
        requirements.append("Hardened runner profile: gVisor runsc runtime must be available")
    elif profile == RunProfile.CLUSTER:
        requirements.append("Cluster runner profile")
    else:
        requirements.append("Local Docker runner with Compose v2")
    for image in manifest.runtime.images:
        if "@sha256:" not in image:
            issues.append(_warn("IMAGE_NOT_DIGEST_PINNED", f"image is not digest-pinned: {image[:200]}"))
    if manifest.runtime.images:
        requirements.append("Pinned images: " + ", ".join(i[:200] for i in manifest.runtime.images))

    gate = manifest.privacy.gate
    if gate in (ExportGate.BLOCKED, ExportGate.NOT_RUN):
        issues.append(_err("PRIVACY_GATE_NOT_PASSED", f"privacy export gate is {gate.value}"))
    elif gate == ExportGate.NEEDS_REVIEW:
        issues.append(_warn("PRIVACY_NEEDS_REVIEW", "privacy export gate requires human review"))

    v = manifest.verification
    claim = claims_problem(manifest.verdict, v)
    if claim is not None:
        issues.append(_err("INCONSISTENT_CLAIMS", claim))

    ours, theirs = _major(TOOL_VERSION), _major(manifest.tool_version)
    if ours is not None and theirs is not None and theirs > ours:
        issues.append(_warn("NEWER_TOOL_VERSION", f"capsule was produced by BugClone {manifest.tool_version}"))

    if report["payload_bytes"] > limits.max_payload_bytes:
        issues.append(_err("PAYLOAD_TOO_LARGE", "capsule non-source payload exceeds the configured cap"))


def _check_portability(
    reader: Reader,
    manifest: CapsuleManifest,
    actual: dict[str, tuple[str, int]],
    issues: list[CapsuleIssue],
    requirements: list[str],
    limits: CapsuleLimits,
) -> None:
    """FP-28: the portability document parses, names only capsule files with matching digests and
    agrees with the manifest runtime."""
    try:
        doc = PortabilityDocument.model_validate(json.loads(reader.read(PORTABILITY_FILE, limits.max_document_bytes)))
    except CapsuleReadError as exc:
        issues.append(_err(exc.code, exc.message, PORTABILITY_FILE))
        return
    except (ValueError, UnicodeDecodeError) as exc:
        summary = _validation_summary(exc) if isinstance(exc, ValidationError) else "not valid UTF-8 JSON"
        issues.append(_err("PORTABILITY_INVALID", summary, PORTABILITY_FILE))
        return
    for item in doc.capsule_files():
        found = actual.get(item.path)
        if found is None:
            issues.append(_err("PORTABILITY_MISSING_FILE", "portability document names an absent file", item.path))
        elif item.sha256 != found[0]:
            issues.append(_err("PORTABILITY_DIGEST_MISMATCH", "file differs from the portability digest", item.path))
    if manifest.portability is not None and manifest.portability.model_dump(mode="json") != doc.model_dump(mode="json"):
        issues.append(_err("PORTABILITY_MISMATCH", "manifest.portability differs from the document", PORTABILITY_FILE))
    if sorted(doc.support_profile_ids) != sorted(manifest.runtime.support_profile_ids):
        issues.append(_err("PORTABILITY_MISMATCH", "support profiles differ from manifest.runtime", PORTABILITY_FILE))
    if doc.run_profile != manifest.runtime.profile:
        issues.append(_err("PORTABILITY_MISMATCH", "run profile differs from manifest.runtime", PORTABILITY_FILE))
    requirements.append("Support profiles: " + ", ".join(doc.support_profile_ids))
    requirements.append("Adapters: " + ", ".join(f"{a.kind}:{a.name}@{a.version}" for a in doc.adapters))
    if doc.event_scripts:
        requirements.append(f"Event scripts: {len(doc.event_scripts)}")
    for device in doc.device_prerequisites:
        tools = ", ".join(device.host_tools) or "none"
        requirements.append(f"Device {device.profile_id} ({device.platform} {device.os_version}); host tools: {tools}")


def _check_source(
    reader: Reader,
    manifest: CapsuleManifest,
    names: set[str],
    listed: dict[str, Any],
    issues: list[CapsuleIssue],
    report: dict[str, Any],
    limits: CapsuleLimits,
) -> None:
    src = manifest.source
    included = manifest.capsule_variant == CapsuleVariant.SOURCE_INCLUDED
    has_archive = any(e.role == "source_archive" for e in listed.values())
    if src.source_included != included:
        issues.append(_err("VARIANT_MISMATCH", "source.source_included contradicts the capsule variant"))
    if included and not has_archive:
        issues.append(_err("MISSING_SOURCE_ARCHIVE", "SOURCE_INCLUDED capsule has no source archive"))
    if not included and has_archive:
        issues.append(_err("VARIANT_MISMATCH", "SOURCE_REFERENCE capsule must not contain source code"))
    if not included:
        target = src.commit or src.snapshot_sha256
        if target is None:
            issues.append(_err("SOURCE_LOCK_MISSING", "SOURCE_REFERENCE capsule lacks a commit or snapshot hash"))
        else:
            report["requirements"].append(
                f"Authorized checkout or approved snapshot of source revision {target} ({src.kind.value})"
            )
    if layout.SOURCE_LOCK not in names:
        return
    try:
        lock = json.loads(reader.read(layout.SOURCE_LOCK, limits.max_document_bytes).decode("utf-8"))
    except CapsuleReadError as exc:
        issues.append(_err(exc.code, exc.message, layout.SOURCE_LOCK))
        return
    except (UnicodeDecodeError, json.JSONDecodeError):
        issues.append(_err("SOURCE_LOCK_INVALID", "source.lock.json is not valid JSON", layout.SOURCE_LOCK))
        return
    if not isinstance(lock, dict):
        issues.append(_err("SOURCE_LOCK_INVALID", "source.lock.json must be an object", layout.SOURCE_LOCK))
        return
    for key in ("commit", "snapshot_sha256"):
        expected = getattr(src, key)
        if expected is not None and lock.get(key) != expected:
            issues.append(
                _err("SOURCE_LOCK_MISMATCH", f"source lock {key} differs from the manifest", layout.SOURCE_LOCK)
            )


def _new_report(path: Path, fmt: str) -> dict[str, Any]:
    return {
        "path": str(path),
        "format": fmt,
        "issues": [],
        "requirements": [],
        "files": [],
        "executable_files": [],
        "limitations": [],
        "entry_count": 0,
        "total_bytes": 0,
        "payload_bytes": 0,
        "signed": False,
    }


def _finish(report: dict[str, Any]) -> CapsuleInspection:
    report["valid"] = not any(i.severity == "error" for i in report["issues"])
    return CapsuleInspection.model_validate(report)


def inspect_capsule(path: Path, *, limits: CapsuleLimits | None = None) -> CapsuleInspection:
    """Inspect a ``.bcz`` archive or capsule directory. Never executes or extracts capsule content.

    Integrity problems do not raise; they are reported as issues and make ``valid`` false.
    """
    limits = limits or CapsuleLimits()
    path = Path(path)
    if path.is_dir():
        report = _new_report(path, "directory")
        if path.is_symlink() or path.is_junction():
            report["issues"].append(_err("SPECIAL_ENTRY", "capsule directory is a symlink"))
            return _finish(report)
        _analyze(DirCapsuleReader(path, limits), report, limits)
        return _finish(report)

    report = _new_report(path, "bcz")
    if not path.is_file():
        report["issues"].append(_err("NOT_FOUND", "capsule file does not exist"))
        return _finish(report)
    report["archive_sha256"] = file_sha256(path)
    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError):
        report["issues"].append(_err("NOT_A_CAPSULE", "file is not a readable zip archive"))
        return _finish(report)
    with zf:
        _analyze(ZipCapsuleReader(zf, limits), report, limits)
    return _finish(report)


def _normalize_hash(value: str) -> str:
    return value if value.startswith("sha256:") else f"sha256:{value}"


def verify_capsule(
    path: Path,
    *,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
    limits: CapsuleLimits | None = None,
) -> CapsuleInspection:
    """Full verification: everything :func:`inspect_capsule` checks, plus the optional Ed25519
    signature (when ``public_key_pem`` is given or ``require_signature``) and an expected manifest
    hash (e.g. ``CapsuleOut.manifest_hash`` recorded by the API)."""
    report = inspect_capsule(path, limits=limits)
    issues = list(report.issues)
    signature_verified: bool | None = None
    manifest = report.manifest
    if manifest is not None:
        if expected_manifest_hash and report.manifest_hash != _normalize_hash(expected_manifest_hash.strip()):
            issues.append(_err("MANIFEST_HASH_MISMATCH", "manifest hash differs from the expected value"))
        if public_key_pem is not None:
            if manifest.signature is None:
                issues.append(_err("SIGNATURE_MISSING", "capsule is not signed"))
                signature_verified = False
            else:
                signature_verified = verify_signature(manifest, public_key_pem)
                if not signature_verified:
                    issues.append(_err("SIGNATURE_INVALID", "manifest signature does not verify"))
        elif require_signature:
            if manifest.signature is None:
                issues.append(_err("SIGNATURE_MISSING", "capsule is not signed"))
            else:
                issues.append(_err("SIGNATURE_UNVERIFIED", "a public key is required to verify the signature"))
            signature_verified = False
    elif require_signature or public_key_pem is not None:
        signature_verified = False
    return report.model_copy(
        update={
            "issues": issues,
            "signature_verified": signature_verified,
            "valid": not any(i.severity == "error" for i in issues),
        }
    )


def ensure_valid(report: CapsuleInspection) -> CapsuleInspection:
    """Raise :class:`IntegrityError` (codes only, no content) unless the report is valid."""
    if not report.valid:
        codes = sorted({i.code for i in report.errors})
        raise IntegrityError("capsule failed verification", details={"issues": codes})
    return report


def _clear_dir(dest: Path, created: bool) -> None:
    if created:
        shutil.rmtree(dest, ignore_errors=True)
        return
    for child in dest.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def extract_capsule(
    path: Path,
    dest: Path,
    *,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
    limits: CapsuleLimits | None = None,
) -> Path:
    """Verify then extract a ``.bcz`` into ``dest`` (absent or empty) and return its resolved path.

    Refuses (``IntegrityError``) before writing anything when verification fails. Every entry is
    written strictly inside ``dest`` with mode 0644 and re-hashed while writing; any deviation
    removes everything extracted so far.
    """
    limits = limits or CapsuleLimits()
    path = Path(path)
    if not path.is_file():
        raise ValidationFailedError("extract requires a .bcz archive file")
    report = ensure_valid(
        verify_capsule(
            path,
            public_key_pem=public_key_pem,
            require_signature=require_signature,
            expected_manifest_hash=expected_manifest_hash,
            limits=limits,
        )
    )
    expected = {f.path: f.sha256 for f in report.files}

    dest = Path(dest)
    if dest.is_symlink():
        raise ValidationFailedError("extraction destination must not be a symlink")
    created = not dest.exists()
    if not created and (not dest.is_dir() or any(dest.iterdir())):
        raise ConflictError("extraction destination must be absent or an empty directory")
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    try:
        with zipfile.ZipFile(path, "r") as zf:
            reader = ZipCapsuleReader(zf, limits)
            scan = reader.scan()
            if scan.issues or set(scan.names) != set(expected):
                raise IntegrityError("capsule changed after verification", details={"issues": ["ARCHIVE_CHANGED"]})
            for name in scan.names:
                target = root.joinpath(*name.split("/"))
                if not target.resolve().is_relative_to(root):
                    raise IntegrityError("entry escapes the destination", details={"issues": ["UNSAFE_PATH"]})
                target.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                with os.fdopen(fd, "wb") as fh:
                    digest, _ = reader.copy_to(name, fh)
                if digest != expected[name]:
                    raise IntegrityError("entry changed after verification", details={"issues": ["HASH_MISMATCH"]})
                os.chmod(target, 0o600)  # capsule content stays private to the extracting user
    except CapsuleReadError as exc:
        _clear_dir(root, created)
        raise IntegrityError("capsule entry could not be extracted", details={"issues": [exc.code]}) from exc
    except BaseException:
        _clear_dir(root, created)
        raise
    return root
