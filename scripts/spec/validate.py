# SPDX-License-Identifier: Apache-2.0
"""Spec guard: validate SDD artifacts against the Master specification (Master §20.4-§20.6).

Usage::

    uv run python scripts/spec/validate.py            # human-readable report, exit 1 on errors
    uv run python scripts/spec/validate.py --json     # machine-readable report on stdout

Checks (SDD-01, SDD-02, SDD-03, SDD-08):

* required SDD artifacts exist: public ones (requirements, traceability, revision manifest, decision
  confirmations, PR template) always; internal ones (constitution, templates, decision register, agent
  rules) when the internal specification is available;
* the revision manifest digest matches the Master spec (a changed Master must be re-baselined);
* ``specs/requirements.yaml``: structure, unique IDs, English titles, valid scope / verification /
  status, section matches the Master, and **every ID found in the Master is present** (no orphan
  and no unknown IDs);
* ``specs/traceability.yaml``: every requirement mapped to at least one existing feature spec, code
  paths and test selectors inside the repository map, acceptance groups are known T/FT/DT IDs;
* feature specs ``specs/NNN-slug/{spec,plan,tasks}.md``: front matter, required sections, every
  referenced ID exists, front matter and traceability agree, tasks are well formed and every
  feature requirement is covered by at least one task (analyze step).

The Master, the Constitution, the decision register and the agent rules are internal: they are read from
the internal specification directory (``speclib.internal_dir``). Without it, every check that needs their
text is listed under SKIPPED with the reason, and all other checks run unchanged.

The checks are structural; they do not replace semantic human review (SDD-08).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import speclib

REQUIRED_ARTIFACTS: tuple[str, ...] = (
    speclib.REQUIREMENTS_FILE.as_posix(),
    speclib.TRACEABILITY_FILE.as_posix(),
    speclib.REVISION_MANIFEST.as_posix(),
    speclib.DECISION_CONFIRMATIONS.as_posix(),
    ".github/pull_request_template.md",
)
#: Artifacts of the internal specification directory (same relative paths inside it).
INTERNAL_ARTIFACTS: tuple[tuple[str, str], ...] = (
    (speclib.CONSTITUTION.as_posix(), "error"),
    (".specify/templates/spec-template.md", "error"),
    (".specify/templates/plan-template.md", "error"),
    (".specify/templates/tasks-template.md", "error"),
    (".specify/templates/adr-template.md", "error"),
    (speclib.DECISIONS.as_posix(), "error"),
    (speclib.AGENT_RULES.as_posix(), "warning"),  # agent rules owned by the integrator (SDD-06)
)

SPEC_SECTIONS = ("Summary", "Scope", "Requirements", "Scenarios", "Acceptance criteria", "Non-goals", "Clarifications")
PLAN_SECTIONS = (
    "Architecture",
    "Contracts",
    "Data model",
    "Security and privacy",
    "Failure handling",
    "Test strategy",
    "Checklist",
)
TASKS_SECTIONS = ("Tasks",)
FEATURE_STATUSES = ("draft", "specified", "ready", "in_progress", "implemented", "verified", "accepted", "blocked")
TASK_STATUSES = ("planned", "in_progress", "done", "blocked")
REQUIREMENT_FIELDS = {"title", "section", "scope", "verification", "status", "stages", "evidence"}
TRACE_FIELDS = {"features", "code_paths", "test_selectors", "acceptance"}
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    features: dict[str, Any] = field(default_factory=dict)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def skip(self, check: str) -> None:
        self.skipped.append(f"{check}: {speclib.INTERNAL_SKIP_REASON}")

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "skipped": self.skipped,
            "summary": self.summary,
            "features": self.features,
        }


# ----------------------------------------------------------------------------- artifacts & manifest


def check_artifacts(root: Path, internal: Path | None, report: Report) -> None:
    for rel in REQUIRED_ARTIFACTS:
        if not (root / rel).is_file():
            report.error(f"required SDD artifact missing: {rel}")
    if internal is None:
        report.skip("internal SDD artifacts (constitution, templates, decision register, agent rules)")
        return
    for rel, severity in INTERNAL_ARTIFACTS:
        if not (internal / rel).is_file():
            message = f"required SDD artifact missing: {rel} (internal specification)"
            if severity == "error":
                report.error(message)
            else:
                report.warn(message + " (owned by the integrator)")


def check_manifest(root: Path, master: speclib.MasterIndex | None, report: Report) -> dict[str, Any]:
    path = root / speclib.REVISION_MANIFEST
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.error(f"{speclib.REVISION_MANIFEST}: invalid JSON ({exc.msg} at line {exc.lineno})")
        return {}
    if not isinstance(loaded, dict):
        report.error(f"{speclib.REVISION_MANIFEST}: must be a JSON object")
        return {}
    manifest: dict[str, Any] = loaded
    for key in ("document", "revision", "commit", "sha256", "approved"):
        if key not in manifest:
            report.error(f"{speclib.REVISION_MANIFEST}: missing key {key!r}")
    if manifest.get("document") != speclib.MASTER_SPEC.as_posix():
        report.error(f"{speclib.REVISION_MANIFEST}: document must be {speclib.MASTER_SPEC.as_posix()}")
    if master is None:
        report.skip("Master digest against the revision manifest")
    elif manifest.get("sha256") != master.sha256:
        report.error(
            "Master spec digest differs from the revision manifest: re-baseline the revision "
            "(new revision-manifest.json, update requirements.yaml master.sha256) and mark dependent "
            "acceptance evidence stale (SDD-01, §20.5)"
        )
    if not isinstance(manifest.get("approved"), bool):
        report.error(f"{speclib.REVISION_MANIFEST}: 'approved' must be a boolean")
    elif not manifest["approved"]:
        report.warn("Master revision is not approved yet (draft baseline); spec-release-check will fail")
    return manifest


# ----------------------------------------------------------------------------- requirements


def check_requirements(
    data: dict[str, Any], master: speclib.MasterIndex | None, manifest: dict[str, Any], report: Report
) -> dict[str, dict[str, Any]]:
    if data.get("schema_version") != "bugclone.requirements.v1":
        report.error("requirements.yaml: schema_version must be 'bugclone.requirements.v1'")
    master_meta = data.get("master") or {}
    if master_meta.get("path") != speclib.MASTER_SPEC.as_posix():
        report.error("requirements.yaml: master.path must point to the Master spec")
    if manifest and master_meta.get("sha256") != manifest.get("sha256"):
        report.error("requirements.yaml: master.sha256 differs from the revision manifest")
    if manifest and master_meta.get("revision") != manifest.get("revision"):
        report.error("requirements.yaml: master.revision differs from the revision manifest")
    reqs = data.get("requirements")
    if not isinstance(reqs, dict):
        report.error("requirements.yaml: 'requirements' must be a mapping of ID -> entry")
        return {}
    valid: dict[str, dict[str, Any]] = {}
    for req_id, entry in reqs.items():
        where = f"requirements.yaml {req_id}"
        if not isinstance(req_id, str) or not speclib.ID_RE.match(req_id):
            report.error(f"requirements.yaml: malformed ID {req_id!r}")
            continue
        if not isinstance(entry, dict):
            report.error(f"{where}: entry must be a mapping")
            continue
        unknown = set(entry) - REQUIREMENT_FIELDS
        if unknown:
            report.error(f"{where}: unknown fields {sorted(unknown)}")
        missing = REQUIREMENT_FIELDS - set(entry) - {"evidence", "stages"}
        if missing:
            report.error(f"{where}: missing fields {sorted(missing)}")
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            report.error(f"{where}: title must be a non-empty string")
        elif _CYRILLIC.search(title):
            report.error(f"{where}: title must be English (Cyrillic characters found)")
        elif len(title) > 200:
            report.error(f"{where}: title longer than 200 characters")
        section = entry.get("section")
        if not isinstance(section, str):
            report.error(f'{where}: section must be a quoted string such as "4.3"')
        elif master is not None and req_id in master.definitions and master.definitions[req_id].section != section:
            report.error(
                f"{where}: section {section!r} differs from the Master definition "
                f"({master.definitions[req_id].section!r}, line {master.definitions[req_id].line})"
            )
        if entry.get("scope") not in speclib.SCOPES:
            report.error(f"{where}: scope must be one of {list(speclib.SCOPES)}")
        verification = entry.get("verification")
        if (
            not isinstance(verification, list)
            or not verification
            or any(v not in speclib.VERIFICATION_METHODS for v in verification)
        ):
            report.error(f"{where}: verification must be a non-empty list of {list(speclib.VERIFICATION_METHODS)}")
        status = entry.get("status")
        if status not in speclib.STATUSES:
            report.error(f"{where}: status must be one of {list(speclib.STATUSES)}")
        stages = entry.get("stages", [])
        if not isinstance(stages, list) or any(not isinstance(s, int) or not 0 <= s <= 29 for s in stages):
            report.error(f"{where}: stages must be a list of stage numbers 0..29")
        evidence = entry.get("evidence", [])
        if not isinstance(evidence, list):
            report.error(f"{where}: evidence must be a list")
        else:
            for item in evidence:
                if not isinstance(item, dict) or not item.get("ref") or not item.get("kind"):
                    report.error(f"{where}: evidence items need 'kind' and 'ref' (immutable link or digest)")
            if status in ("verified", "accepted") and not evidence:
                report.error(f"{where}: status {status!r} requires immutable evidence (§20.5)")
        valid[req_id] = entry
    if master is None:
        report.skip("Master IDs and sections against requirements.yaml")
        return valid
    master_ids = master.all_ids
    missing_ids = speclib.sort_ids(master_ids - set(valid))
    unknown_ids = speclib.sort_ids(set(valid) - master_ids)
    for req_id in missing_ids:
        line = master.definitions[req_id].line if req_id in master.definitions else master.references[req_id][0]
        report.error(f"requirements.yaml: Master ID {req_id} (line {line}) is missing")
    for req_id in unknown_ids:
        report.error(f"requirements.yaml: {req_id} is not defined or referenced in the Master spec")
    for req_id, line in master.duplicate_definitions:
        report.error(f"Master spec defines {req_id} twice (line {line}); raise a change request")
    for req_id in master.undefined_references:
        report.warn(f"Master spec references {req_id} without defining it")
    return valid


# ----------------------------------------------------------------------------- traceability


def check_traceability(
    root: Path,
    data: dict[str, Any],
    requirements: dict[str, dict[str, Any]],
    feature_ids: set[str],
    report: Report,
) -> dict[str, dict[str, Any]]:
    if data.get("schema_version") != "bugclone.traceability.v1":
        report.error("traceability.yaml: schema_version must be 'bugclone.traceability.v1'")
    trace = data.get("trace")
    if not isinstance(trace, dict):
        report.error("traceability.yaml: 'trace' must be a mapping of ID -> entry")
        return {}
    valid: dict[str, dict[str, Any]] = {}
    for req_id, entry in trace.items():
        where = f"traceability.yaml {req_id}"
        if req_id not in requirements:
            report.error(f"{where}: unknown requirement ID")
            continue
        if not isinstance(entry, dict):
            report.error(f"{where}: entry must be a mapping")
            continue
        unknown = set(entry) - TRACE_FIELDS
        if unknown:
            report.error(f"{where}: unknown fields {sorted(unknown)}")
        features = entry.get("features")
        if not isinstance(features, list) or not features:
            report.error(f"{where}: must map to at least one feature spec (SDD-02)")
        else:
            for feature in features:
                if feature not in feature_ids:
                    report.error(f"{where}: feature {feature!r} has no specs/{feature}/ directory")
        for key in ("code_paths", "test_selectors"):
            paths = entry.get(key, [])
            if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
                report.error(f"{where}: {key} must be a list of repository paths")
                continue
            for path in paths:
                if not speclib.in_repo_map(path):
                    report.error(f"{where}: {key} entry {path!r} is outside the repository map (guide §2)")
                elif not (root / path).exists():
                    # A selector that names no real location proves nothing (SDD-02): the tests or
                    # code it promises must exist before the trace may point at them.
                    report.error(f"{where}: {key} entry {path!r} does not exist in the repository")
        if not entry.get("code_paths"):
            report.error(f"{where}: code_paths must name at least one implementing location")
        if not entry.get("test_selectors"):
            report.error(f"{where}: test_selectors must name at least one test location")
        acceptance = entry.get("acceptance", [])
        if not isinstance(acceptance, list):
            report.error(f"{where}: acceptance must be a list of T/FT/DT IDs")
        else:
            for acc in acceptance:
                if acc not in requirements:
                    report.error(f"{where}: acceptance group {acc!r} is not a known ID")
                elif speclib.id_kind(acc) not in speclib.ACCEPTANCE_KINDS:
                    report.error(f"{where}: acceptance group {acc!r} must be a T/FT/DT ID")
        valid[req_id] = entry
    for req_id in speclib.sort_ids(set(requirements) - set(valid)):
        report.error(f"traceability.yaml: {req_id} has no trace entry (SDD-02 requires 100% mapping)")
    return valid


# ----------------------------------------------------------------------------- feature specs


def _check_sections(name: str, body: str, required: tuple[str, ...], report: Report) -> None:
    headings = [h.lower() for h in speclib.markdown_headings(body)]
    for section in required:
        if not any(h == section.lower() or h.startswith(section.lower() + " ") for h in headings):
            report.error(f"{name}: missing section '## {section}'")


def check_features(
    root: Path,
    requirements: dict[str, dict[str, Any]],
    trace: dict[str, dict[str, Any]],
    report: Report,
) -> None:
    seen_tasks: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    features_by_req: dict[str, set[str]] = {}
    for req_id, entry in trace.items():
        for feature in entry.get("features") or []:
            features_by_req.setdefault(feature, set()).add(req_id)
    for path in speclib.feature_dirs(root):
        feature = speclib.load_feature(path)
        fid = feature.feature_id
        rel = f"specs/{fid}"
        summary: dict[str, Any] = {"requirements": 0, "acceptance": 0, "tasks": 0, "uncovered_by_tasks": []}
        report.features[fid] = summary
        for name in feature.missing_files:
            report.error(f"{rel}: missing {name} (specify/plan/tasks are mandatory, SDD-03)")
        for name, meta in (
            ("spec.md", feature.spec_meta),
            ("plan.md", feature.plan_meta),
            ("tasks.md", feature.tasks_meta),
        ):
            if name in feature.missing_files:
                continue
            if meta is None:
                report.error(f"{rel}/{name}: YAML front matter missing")
            elif meta.get("feature") != fid:
                report.error(f"{rel}/{name}: front matter 'feature' must be {fid!r}")
        meta = feature.spec_meta or {}
        status = meta.get("status")
        if status not in FEATURE_STATUSES:
            report.error(f"{rel}/spec.md: status must be one of {list(FEATURE_STATUSES)}")
        summary["status"] = status
        if not isinstance(meta.get("title"), str) or not meta.get("title"):
            report.error(f"{rel}/spec.md: front matter 'title' is required")
        declared_reqs = meta.get("requirements") or []
        declared_acc = meta.get("acceptance") or []
        for key, values in (("requirements", declared_reqs), ("acceptance", declared_acc)):
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                report.error(f"{rel}/spec.md: front matter {key!r} must be a list of IDs")
                continue
            for value in values:
                if value not in requirements:
                    report.error(f"{rel}/spec.md: front matter {key} lists unknown ID {value!r}")
        summary["requirements"] = len(declared_reqs)
        summary["acceptance"] = len(declared_acc)
        mapped = features_by_req.get(fid, set())
        declared = set(declared_reqs) | set(declared_acc)
        for req_id in speclib.sort_ids(mapped - declared):
            report.error(f"{rel}/spec.md: traceability maps {req_id} to this feature but the spec does not list it")
        for req_id in speclib.sort_ids(declared - mapped):
            if req_id in requirements:
                report.error(f"{rel}/spec.md: lists {req_id} but traceability.yaml does not map it to {fid}")
        prefix = meta.get("task_prefix")
        if not isinstance(prefix, str) or not re.match(r"^[A-Z][A-Z0-9]*$", prefix):
            report.error(f"{rel}/spec.md: front matter 'task_prefix' must be an upper-case token")
        elif prefix in prefixes:
            report.error(f"{rel}/spec.md: task_prefix {prefix!r} already used by {prefixes[prefix]}")
        else:
            prefixes[prefix] = fid
        if "spec.md" not in feature.missing_files:
            _check_sections(f"{rel}/spec.md", feature.spec_body, SPEC_SECTIONS, report)
        if "plan.md" not in feature.missing_files:
            _check_sections(f"{rel}/plan.md", feature.plan_body, PLAN_SECTIONS, report)
        if "tasks.md" not in feature.missing_files:
            _check_sections(f"{rel}/tasks.md", feature.tasks_body, TASKS_SECTIONS, report)
        for name, body in (
            ("spec.md", feature.spec_body),
            ("plan.md", feature.plan_body),
            ("tasks.md", feature.tasks_body),
        ):
            for req_id in sorted(set(speclib.find_ids(body))):
                if req_id not in requirements:
                    report.error(f"{rel}/{name}: references unknown ID {req_id}")
        tasks, problems = speclib.parse_tasks(feature.tasks_body)
        for problem in problems:
            report.error(f"{rel}/tasks.md: {problem}")
        summary["tasks"] = len(tasks)
        if not tasks and "tasks.md" not in feature.missing_files:
            report.error(f"{rel}/tasks.md: no tasks found (expected '### {prefix}-01 Title' blocks)")
        covered: set[str] = set()
        local_ids = {t.task_id for t in tasks}
        for task in tasks:
            where = f"{rel}/tasks.md {task.task_id}"
            if task.task_id in seen_tasks:
                report.error(f"{where}: task ID already used in {seen_tasks[task.task_id]}")
            seen_tasks[task.task_id] = fid
            if isinstance(prefix, str) and not task.task_id.startswith(prefix + "-"):
                report.error(f"{where}: task ID must start with the feature prefix {prefix}-")
            for fld in ("Requirements", "Depends on", "Files", "Verify", "Status"):
                if not task.fields.get(fld):
                    report.error(f"{where}: missing '- **{fld}:**' line")
            ids = speclib.find_ids(task.fields.get("Requirements", ""))
            if not ids:
                report.error(f"{where}: must reference at least one requirement or acceptance ID")
            covered.update(ids)
            deps = task.fields.get("Depends on", "")
            if deps and deps.lower() not in ("none", "-"):
                for dep in re.split(r"[,\s]+", deps):
                    if dep and dep not in local_ids and dep not in seen_tasks:
                        report.error(f"{where}: depends on unknown task {dep!r}")
            if task.fields.get("Status") and task.fields["Status"] not in TASK_STATUSES:
                report.error(f"{where}: status must be one of {list(TASK_STATUSES)}")
        uncovered = speclib.sort_ids(set(declared_reqs) - covered)
        summary["uncovered_by_tasks"] = uncovered
        for req_id in uncovered:
            report.error(f"{rel}/tasks.md: requirement {req_id} has no task (orphan requirement, SDD-03 analyze)")


# ----------------------------------------------------------------------------- evidence


def check_evidence(root: Path, requirements: dict[str, dict[str, Any]], report: Report) -> None:
    """Recorded evidence items (SDD-11): known fields and values, existing repository files whose
    digest still matches, and no acceptance claimed for evidence produced by an automated agent."""
    for req_id, entry in requirements.items():
        evidence = entry.get("evidence") or []
        if not isinstance(evidence, list):
            continue
        for index, item in enumerate(evidence):
            if not isinstance(item, dict) or not item.get("ref") or not item.get("kind"):
                continue  # reported by check_requirements
            where = f"requirements.yaml {req_id} evidence[{index}]"
            unknown = set(item) - speclib.EVIDENCE_FIELDS
            if unknown:
                report.error(f"{where}: unknown fields {sorted(unknown)}")
            if item["kind"] not in speclib.VERIFICATION_METHODS:
                report.error(f"{where}: kind must be one of {list(speclib.VERIFICATION_METHODS)}")
            result = item.get("result")
            if result is not None and result not in speclib.EVIDENCE_RESULTS:
                report.error(f"{where}: result must be one of {list(speclib.EVIDENCE_RESULTS)}")
            if "accepted" in item and not isinstance(item["accepted"], bool):
                report.error(f"{where}: accepted must be true or false")
            by = str(item.get("by") or "")
            if item.get("accepted") is True and (not by or by.startswith(speclib.AUTOMATED_BY)):
                report.error(f"{where}: evidence by {by or 'nobody'!r} cannot be accepted; only a maintainer accepts")
            ref = str(item["ref"])
            if not speclib.is_repo_ref(ref):
                continue
            path = root / ref
            if not path.is_file():
                report.error(f"{where}: evidence file {ref} does not exist")
                continue
            digest = item.get("sha256")
            if digest is None:
                report.warn(f"{where}: {ref} has no sha256 (evidence should be immutable)")
            elif speclib.file_digest(path) != digest:
                report.error(f"{where}: {ref} changed after it was recorded (sha256 drift); re-record the evidence")


# ----------------------------------------------------------------------------- driver


def validate(root: Path) -> Report:
    report = Report()
    internal = speclib.internal_dir(root)
    master: speclib.MasterIndex | None = None
    if internal is not None:
        master_path = internal / speclib.MASTER_SPEC
        if not master_path.is_file():
            report.error(f"Master spec not found: {speclib.MASTER_SPEC.as_posix()} in {internal}")
            return report
        master = speclib.parse_master(master_path)
    check_artifacts(root, internal, report)
    manifest = check_manifest(root, master, report)
    requirements: dict[str, dict[str, Any]] = {}
    trace: dict[str, dict[str, Any]] = {}
    try:
        if (root / speclib.REQUIREMENTS_FILE).is_file():
            requirements = check_requirements(speclib.load_requirements(root), master, manifest, report)
        feature_ids = {p.name for p in speclib.feature_dirs(root)}
        if (root / speclib.TRACEABILITY_FILE).is_file():
            trace = check_traceability(root, speclib.load_traceability(root), requirements, feature_ids, report)
        check_features(root, requirements, trace, report)
        check_evidence(root, requirements, report)
    except speclib.DuplicateKeyError as exc:
        report.error(f"duplicate ID / key: {exc}")
    except Exception as exc:  # YAML/IO errors become a readable report entry
        report.error(f"{type(exc).__name__}: {exc}")
    kinds = {kind: 0 for kind in speclib.KINDS}
    for req_id in requirements:
        kinds[speclib.id_kind(req_id)] += 1
    report.summary = {
        "master_sha256": master.sha256 if master is not None else manifest.get("sha256"),
        "master_ids": len(master.all_ids) if master is not None else None,
        "requirements": len(requirements),
        "by_kind": kinds,
        "traced": len(trace),
        "features": len(report.features),
    }
    return report


def render(report: Report) -> str:
    lines = ["BugClone spec guard (validate)"]
    summary = report.summary
    if summary:
        master_ids = summary["master_ids"] if summary["master_ids"] is not None else "n/a"
        lines.append(
            f"  master IDs: {master_ids}  requirements: {summary['requirements']}  "
            f"traced: {summary['traced']}  feature specs: {summary['features']}"
        )
        lines.append("  by kind: " + ", ".join(f"{k}={v}" for k, v in summary["by_kind"].items()))
    for fid, info in report.features.items():
        lines.append(
            f"  {fid}: status={info.get('status')} requirements={info['requirements']} "
            f"acceptance={info['acceptance']} tasks={info['tasks']}"
        )
    for warning in report.warnings:
        lines.append(f"WARNING: {warning}")
    for skipped in report.skipped:
        lines.append(f"SKIPPED: {skipped}")
    for error in report.errors:
        lines.append(f"ERROR: {error}")
    lines.append("OK" if report.ok else f"FAILED with {len(report.errors)} error(s)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    speclib.configure_stdout()
    parser = argparse.ArgumentParser(description="Validate BugClone SDD artifacts (spec guard).")
    parser.add_argument("--root", type=Path, default=speclib.repo_root(), help="repository root")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args(argv)
    report = validate(args.root.resolve())
    if args.json:
        print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
    else:
        print(render(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
