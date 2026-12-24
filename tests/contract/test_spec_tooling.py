# SPDX-License-Identifier: Apache-2.0
"""SDD tooling contracts: spec guard, traceability and contract drift (Master §20.4-§20.6).

The scripts are run as subprocesses with ``--root`` against

* the real repository (the checked-in SDD artifacts must pass), and
* a miniature repository generated per test, which is then broken in one specific way to prove that
  each check actually detects the problem it is responsible for (missing, unknown and duplicate
  IDs, orphan requirements, digest drift, unknown test IDs, release gaps, schema drift, ...).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
VALIDATE = "scripts/spec/validate.py"
TRACE = "scripts/spec/check_traceability.py"
DRIFT = "scripts/spec/check_contract_drift.py"
ANALYZE = "scripts/spec/analyze.py"

RunJson = Callable[..., tuple[int, dict[str, Any]]]

INTERNAL = "internal"
MASTER_PATH = f"{INTERNAL}/docs/specifications/technical-specification.md"
DECISIONS_PATH = f"{INTERNAL}/docs/specifications/decisions.md"
MANIFEST = "specs/revision-manifest.json"
CONFIRMATIONS = "specs/decision-confirmations.json"

MASTER = """# Mini Master specification

Fictional requirements used by the BugClone contract tests.

## 4. Functional requirements

### 4.1. Projects

| ID | Requirement | Acceptance |
|---|---|---|
| FR-01 | Create a project | T-01 |
| FR-02 | Delete a project created by FR-01 | T-01 |

## 14. Tests

### 14.4. Mandatory tests

| Test ID | Check | Expected |
|---|---|---|
| T-01 | Cross-project access is denied | 404 without disclosure |
"""

SPEC_MD = """---
feature: 001-projects
title: "Projects"
status: specified
master_revision: mini-1
task_prefix: PROJ
requirements: [FR-01, FR-02]
acceptance: [T-01]
---

# Feature specification: Projects

## Summary

Projects are the security boundary.

## Scope

Create and delete projects.

## Requirements

- FR-01 create a project.
- FR-02 delete a project.

## Scenarios

An owner creates and deletes a project.

## Acceptance criteria

- T-01 cross-project access is denied.

## Non-goals

Billing.

## Clarifications

None.
"""

PLAN_MD = """---
feature: 001-projects
---

# Implementation plan: Projects

## Architecture

FastAPI routes in apps/api.

## Contracts

ProjectCreate, ProjectOut.

## Data model

projects table.

## Security and privacy

Project-scoped queries.

## Failure handling

Conflicts return 409.

## Test strategy

Unit and integration tests.

## Checklist

- [x] Contracts reviewed.
"""

TASKS_MD = """---
feature: 001-projects
---

# Tasks: Projects

## Tasks

### PROJ-01 Project lifecycle

- **Requirements:** FR-01, FR-02, T-01
- **Depends on:** none
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** planned
"""

PY_TEST = """import pytest


@pytest.mark.req("FR-01", "T-01")
def test_create_project() -> None:
    assert True


@pytest.mark.req("FR-02")
def test_delete_project() -> None:
    assert True
"""

RUST_TEST = """#[cfg(test)]
mod tests {
    // req: FR-01
    #[test]
    fn creates_project() {}
}
"""

TS_TEST = """import { test } from "vitest";

test("[FR-02, T-01] deletes a project", () => {});
"""


def _digest(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _requirement(title: str, section: str, scope: str = "core") -> dict[str, Any]:
    return {
        "title": title,
        "section": section,
        "scope": scope,
        "verification": ["test"],
        "status": "specified",
        "stages": [2],
        "evidence": [],
    }


class MiniRepo:
    """A minimal, valid SDD repository that individual tests break on purpose."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def write_json(self, rel: str, data: Any) -> None:
        self.write(rel, json.dumps(data, indent=2, sort_keys=True) + "\n")

    def write_yaml(self, rel: str, data: Any) -> None:
        self.write(rel, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    def load_yaml(self, rel: str) -> Any:
        return yaml.safe_load(self.read(rel))

    def build(self) -> MiniRepo:
        digest = _digest(MASTER)
        # The internal specification set lives in the git-ignored internal/ checkout (same relative paths).
        self.write(f"{INTERNAL}/docs/specifications/technical-specification.md", MASTER)
        self.write_json(
            MANIFEST,
            {
                "document": "docs/specifications/technical-specification.md",
                "revision": "mini-1",
                "commit": "0" * 40,
                "sha256": digest,
                "approved": True,
            },
        )
        self.write_json(CONFIRMATIONS, {"schema_version": "bugclone.decision-confirmations.v1", "confirmations": []})
        self.write(f"{INTERNAL}/docs/specifications/decisions.md", "# Decisions\n\nNone yet.\n")
        self.write(f"{INTERNAL}/.specify/memory/constitution.md", "# Constitution\n\nTests first.\n")
        for name in ("spec", "plan", "tasks", "adr"):
            self.write(f"{INTERNAL}/.specify/templates/{name}-template.md", f"# {name} template\n")
        self.write(".github/pull_request_template.md", "## Requirements\n\nIDs:\n")
        self.write(f"{INTERNAL}/AGENTS.md", "# Agent rules\n\nNever change requirements silently.\n")
        self.write_yaml(
            "specs/requirements.yaml",
            {
                "schema_version": "bugclone.requirements.v1",
                "master": {
                    "path": "docs/specifications/technical-specification.md",
                    "revision": "mini-1",
                    "sha256": digest,
                },
                "requirements": {
                    "FR-01": _requirement("Create a project", "4.1"),
                    "FR-02": _requirement("Delete a project", "4.1"),
                    "T-01": _requirement("Cross-project access is denied", "14.4"),
                },
            },
        )
        trace_entry = {"features": ["001-projects"], "code_paths": ["apps/api"], "test_selectors": ["apps/api/tests"]}
        self.write_yaml(
            "specs/traceability.yaml",
            {
                "schema_version": "bugclone.traceability.v1",
                "trace": {
                    "FR-01": {**trace_entry, "acceptance": ["T-01"]},
                    "FR-02": {**trace_entry, "acceptance": ["T-01"]},
                    "T-01": dict(trace_entry),
                },
            },
        )
        self.write("specs/001-projects/spec.md", SPEC_MD)
        self.write("specs/001-projects/plan.md", PLAN_MD)
        self.write("specs/001-projects/tasks.md", TASKS_MD)
        self.write("apps/api/tests/test_projects.py", PY_TEST)
        self.write("packages/engine-rs/src/lib.rs", RUST_TEST)
        self.write("apps/web/tests/projects.test.ts", TS_TEST)
        return self

    def edit_requirements(self, change: Callable[[dict[str, Any]], None]) -> None:
        data = self.load_yaml("specs/requirements.yaml")
        change(data)
        self.write_yaml("specs/requirements.yaml", data)

    def edit_trace(self, change: Callable[[dict[str, Any]], None]) -> None:
        data = self.load_yaml("specs/traceability.yaml")
        change(data)
        self.write_yaml("specs/traceability.yaml", data)

    def drop_internal(self) -> None:
        """Public mode: the internal specification set is not available."""
        shutil.rmtree(self.root / INTERNAL)


@pytest.fixture(autouse=True)
def _no_configured_internal_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each test decides where the internal specification set is; a developer's setting must not leak in.
    monkeypatch.delenv("BUGCLONE_INTERNAL_DIR", raising=False)


@pytest.fixture
def mini(tmp_path: Path) -> MiniRepo:
    return MiniRepo(tmp_path / "repo").build()


@pytest.fixture
def speclib(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "spec"))
    module = importlib.import_module("speclib")
    yield module
    sys.modules.pop("speclib", None)


def _has(messages: list[str], *fragments: str) -> bool:
    return any(all(fragment in message for fragment in fragments) for message in messages)


# ----------------------------------------------------------------------------- real repository


@pytest.mark.req("SDD-01", "SDD-02", "SDD-08")
def test_repository_spec_guard_passes(run_json: RunJson) -> None:
    code, report = run_json(VALIDATE)
    assert code == 0, report["errors"]
    summary = report["summary"]
    if report["skipped"]:  # public checkout: the Master is not available, its checks are reported as skipped
        assert summary["master_ids"] is None and summary["requirements"] == summary["traced"]
    else:
        assert summary["master_ids"] == summary["requirements"] == summary["traced"]
    assert summary["features"] >= 26
    assert all(info["uncovered_by_tasks"] == [] for info in report["features"].values())


@pytest.mark.req("SDD-03", "SDD-10")
def test_repository_analyze_records_are_current(run_json: RunJson) -> None:
    code, report = run_json(ANALYZE, "--check")
    assert code == 0, (report["stale"], {k: v["findings"] for k, v in report["features"].items() if v["errors"]})
    assert len(report["features"]) >= 26


@pytest.mark.req("SDD-02", "SDD-08")
def test_repository_traceability_report_passes(run_json: RunJson) -> None:
    code, report = run_json(TRACE)
    assert code == 0, report["errors"]
    assert report["files_scanned"] > 0
    assert report["tests_with_ids"] > 0
    assert set(report["requirements"]) and all("coverage" in v for v in report["requirements"].values())


@pytest.mark.req("SDD-04", "SDD-08", "NFR-21")
def test_repository_contract_drift_passes(run_json: RunJson) -> None:
    code, report = run_json(DRIFT)
    assert code == 0, report["errors"]
    assert report["schema_export"]["ok"] is True
    assert report["orphan_schemas"] == []


# ----------------------------------------------------------------------------- validate.py


@pytest.mark.req("SDD-02", "SDD-08")
def test_mini_repository_is_valid(mini: MiniRepo, run_json: RunJson) -> None:
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]
    assert report["warnings"] == []
    assert report["summary"]["master_ids"] == 3
    assert report["summary"]["by_kind"]["FR"] == 2
    assert report["features"]["001-projects"]["tasks"] == 1


@pytest.mark.req("SDD-08")
def test_missing_master_id_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"].pop("FR-02"))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "Master ID FR-02", "is missing")


@pytest.mark.req("SDD-08")
def test_unknown_requirement_id_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"].update({"FR-09": _requirement("Invented", "4.1")}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-09", "not defined or referenced in the Master")


@pytest.mark.req("SDD-08")
def test_duplicate_requirement_key_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    text = mini.read("specs/requirements.yaml")
    duplicate = '  FR-01:\n    title: Duplicate\n    section: "4.1"\n'
    mini.write("specs/requirements.yaml", text.replace("  FR-02:\n", duplicate + "  FR-02:\n", 1))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "duplicate", "FR-01")


@pytest.mark.req("SDD-08")
def test_duplicate_master_definition_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    master = MASTER.replace("| T-01 | Cross-project", "| FR-01 | Again |\n| T-01 | Cross-project")
    mini.write(MASTER_PATH, master)
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "defines FR-01 twice")


@pytest.mark.req("SDD-01", "SDD-09")
def test_changed_master_requires_rebaseline(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write(MASTER_PATH, MASTER + "\nA silent edit.\n")
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "digest differs from the revision manifest")


@pytest.mark.req("SDD-01")
def test_unapproved_master_is_a_warning(mini: MiniRepo, run_json: RunJson) -> None:
    manifest = json.loads(mini.read(MANIFEST))
    manifest["approved"] = False
    mini.write_json(MANIFEST, manifest)
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0
    assert _has(report["warnings"], "not approved")


@pytest.mark.req("SDD-01")
def test_revision_manifest_must_be_a_json_object(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write_json(MANIFEST, ["not", "an", "object"])
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "revision-manifest.json", "must be a JSON object")


@pytest.mark.req("SDD-08", "NFR-28")
def test_requirement_titles_must_be_english(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"]["FR-01"].update({"title": "Создать проект"}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-01", "must be English")


@pytest.mark.req("SDD-08")
def test_wrong_section_and_invalid_fields_are_reported(mini: MiniRepo, run_json: RunJson) -> None:
    def change(data: dict[str, Any]) -> None:
        data["requirements"]["FR-01"].update({"section": "9.9", "scope": "someday", "verification": ["vibes"]})

    mini.edit_requirements(change)
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-01", "differs from the Master definition")
    assert _has(report["errors"], "FR-01", "scope must be one of")
    assert _has(report["errors"], "FR-01", "verification must be")


@pytest.mark.req("SDD-08", "SDD-11")
def test_verified_status_requires_evidence(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"]["FR-01"].update({"status": "verified"}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-01", "requires immutable evidence")


@pytest.mark.req("SDD-02")
def test_unmapped_requirement_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_trace(lambda d: d["trace"].pop("T-01"))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "T-01 has no trace entry")


@pytest.mark.req("SDD-02")
def test_trace_paths_must_stay_in_repository_map(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_trace(lambda d: d["trace"]["FR-01"].update({"code_paths": ["../outside"], "features": ["999-nope"]}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-01", "outside the repository map")
    assert _has(report["errors"], "FR-01", "999-nope")


@pytest.mark.req("SDD-02")
def test_trace_paths_must_exist(mini: MiniRepo, run_json: RunJson) -> None:
    # tests/security is in the repository map (guide §2) but was never created in the mini repository.
    mini.edit_trace(lambda d: d["trace"]["FR-02"].update({"test_selectors": ["apps/api/tests", "tests/security"]}))
    mini.edit_trace(lambda d: d["trace"]["T-01"].update({"code_paths": ["benchmarks/suites"]}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-02", "'tests/security' does not exist")
    assert _has(report["errors"], "T-01", "'benchmarks/suites' does not exist")
    assert not _has(report["errors"], "apps/api/tests")


@pytest.mark.req("SDD-03")
def test_orphan_requirement_without_task_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("specs/001-projects/tasks.md", TASKS_MD.replace("FR-01, FR-02, T-01", "FR-01, T-01"))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "requirement FR-02 has no task")
    assert report["features"]["001-projects"]["uncovered_by_tasks"] == ["FR-02"]


@pytest.mark.req("SDD-03")
def test_feature_spec_structure_is_enforced(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("specs/001-projects/spec.md", SPEC_MD.replace("## Non-goals\n\nBilling.\n\n", ""))
    (mini.root / "specs/001-projects/plan.md").unlink()
    mini.write(
        "specs/001-projects/tasks.md",
        TASKS_MD.replace("- **Depends on:** none\n", "- **Depends on:** PROJ-07\n").replace("planned", "someday"),
    )
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "spec.md", "missing section '## Non-goals'")
    assert _has(report["errors"], "missing plan.md")
    assert _has(report["errors"], "PROJ-01", "depends on unknown task 'PROJ-07'")
    assert _has(report["errors"], "PROJ-01", "status must be one of")


@pytest.mark.req("SDD-02", "SDD-03")
def test_spec_and_traceability_must_agree(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("specs/001-projects/spec.md", SPEC_MD.replace("requirements: [FR-01, FR-02]", "requirements: [FR-01]"))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "traceability maps FR-02 to this feature but the spec does not list it")


@pytest.mark.req("SDD-08")
def test_unknown_id_in_feature_text_is_reported(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("specs/001-projects/plan.md", PLAN_MD + "\nSee also NFR-42.\n")
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "plan.md", "references unknown ID NFR-42")


@pytest.mark.req("SDD-06", "SDD-07")
def test_missing_governance_artifacts_are_reported(mini: MiniRepo, run_json: RunJson) -> None:
    (mini.root / ".github/pull_request_template.md").unlink()
    (mini.root / INTERNAL / "AGENTS.md").unlink()
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "required SDD artifact missing: .github/pull_request_template.md")
    assert _has(report["warnings"], "AGENTS.md")


# ----------------------------------------------------------------------------- speclib


@pytest.mark.req("SDD-08")
def test_id_ranges_are_expanded(speclib: ModuleType) -> None:
    en_dash = chr(0x2013)  # the Master writes ranges with an en dash
    text = f"FR-10{en_dash}12, T-03/11{en_dash}13/18 and NFR-05; not XFR-01 or FR-1"
    assert speclib.find_ids(text) == [
        "FR-10",
        "FR-11",
        "FR-12",
        "T-03",
        "T-11",
        "T-12",
        "T-13",
        "T-18",
        "NFR-05",
    ]
    assert speclib.id_kind("SDD-04") == "SDD"
    assert speclib.sort_ids(["T-02", "G-01", "FR-10", "FR-02"]) == ["G-01", "FR-02", "FR-10", "T-02"]


@pytest.mark.req("SDD-08")
def test_duplicate_yaml_keys_raise(speclib: ModuleType) -> None:
    with pytest.raises(speclib.DuplicateKeyError):
        speclib.load_yaml_text("a: 1\nb: 2\na: 3\n")
    assert speclib.load_yaml_text("a: 1\nb: [x]\n") == {"a": 1, "b": ["x"]}


@pytest.mark.req("SDD-02")
def test_repository_map_rejects_paths_outside_the_guide(speclib: ModuleType) -> None:
    assert speclib.in_repo_map("apps/api/tests")
    assert speclib.in_repo_map("packages/domain")
    assert not speclib.in_repo_map("apps/apiserver")
    assert not speclib.in_repo_map("/etc")
    assert not speclib.in_repo_map("../apps/api")


@pytest.mark.req("SDD-01")
def test_master_parser_counts_real_master(speclib: ModuleType) -> None:
    master = speclib.internal_path(REPO_ROOT, speclib.MASTER_SPEC)
    if master is None:
        pytest.skip(speclib.INTERNAL_SKIP_REASON)
    index = speclib.parse_master(master)
    manifest = json.loads((REPO_ROOT / speclib.REVISION_MANIFEST).read_text(encoding="utf-8"))
    assert index.sha256 == manifest["sha256"]
    assert len(index.all_ids) == sum(manifest["ids"].values())
    assert index.duplicate_definitions == []


# ----------------------------------------------------------------------------- check_traceability.py


@pytest.mark.req("SDD-02", "SDD-05")
def test_traceability_collects_python_rust_and_typescript(mini: MiniRepo, run_json: RunJson) -> None:
    code, report = run_json(TRACE, "--root", str(mini.root))
    assert code == 0, report["errors"]
    reqs = report["requirements"]
    assert reqs["FR-01"]["coverage"] == "covered"
    assert any(node.endswith("::test_create_project") for node in reqs["FR-01"]["tests"])
    assert any(node.endswith("::creates_project") for node in reqs["FR-01"]["tests"])
    assert any("projects.test.ts" in node for node in reqs["FR-02"]["tests"])
    assert reqs["T-01"]["coverage"] == "covered"
    assert report["files_scanned"] == 3


@pytest.mark.req("SDD-02", "SDD-05")
def test_typescript_title_scan_is_linear_on_backslash_runs(speclib: ModuleType) -> None:
    trace = importlib.import_module("check_traceability")
    try:
        started = time.perf_counter()
        assert trace._TS_CALL.search('it("' + "\\a" * 5000) is None
        assert time.perf_counter() - started < 2.0
        match = trace._TS_CALL.search('it("say \\"hi\\" [FR-02]", () => {})')
        assert match is not None and match.group(2) == 'say \\"hi\\" [FR-02]'
    finally:
        sys.modules.pop("check_traceability", None)


@pytest.mark.req("SDD-08")
def test_unknown_and_malformed_test_ids_fail(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write(
        "apps/api/tests/test_bad.py",
        'import pytest\n\nIDS = ("FR-01",)\n\n\n'
        '@pytest.mark.req("FR-77")\ndef test_unknown() -> None: ...\n\n\n'
        '@pytest.mark.req("FR-1")\ndef test_malformed() -> None: ...\n\n\n'
        "@pytest.mark.req(*IDS)\ndef test_dynamic() -> None: ...\n",
    )
    code, report = run_json(TRACE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "unknown requirement ID FR-77")
    assert _has(report["errors"], "test_malformed", "malformed requirement ID 'FR-1'")
    assert _has(report["errors"], "test_dynamic", "not a string literal")


@pytest.mark.req("SDD-02")
def test_tests_outside_declared_selectors_are_flagged(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("tests/e2e/test_flow.py", 'import pytest\n\n\n@pytest.mark.req("FR-01")\ndef test_flow() -> None: ...\n')
    code, report = run_json(TRACE, "--root", str(mini.root))
    assert code == 0
    assert _has(report["warnings"], "FR-01", "outside declared test_selectors")


@pytest.mark.req("SDD-11")
def test_release_gate_passes_when_everything_is_covered(mini: MiniRepo, run_json: RunJson) -> None:
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 0, report["release_gaps"]
    assert report["release_gaps"] == []


def _drop_fr02_tests(mini: MiniRepo) -> None:
    mini.write("apps/api/tests/test_projects.py", PY_TEST.split('@pytest.mark.req("FR-02")')[0])
    mini.write(
        "apps/web/tests/projects.test.ts", 'import { test } from "vitest";\n\ntest("[T-01] denied", () => {});\n'
    )


@pytest.mark.req("SDD-02", "SDD-11")
def test_acceptance_group_tests_cover_their_requirements(mini: MiniRepo, run_json: RunJson) -> None:
    _drop_fr02_tests(mini)
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 0, report["release_gaps"]
    assert report["requirements"]["FR-02"]["coverage"] == "covered_via_acceptance"
    assert report["requirements"]["FR-02"]["via_acceptance"] == ["T-01"]


@pytest.mark.req("SDD-11")
def test_release_gate_fails_on_uncovered_requirement(mini: MiniRepo, run_json: RunJson) -> None:
    _drop_fr02_tests(mini)
    mini.edit_trace(lambda d: d["trace"]["FR-02"].update({"acceptance": []}))
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "FR-02: uncovered")


@pytest.mark.req("SDD-11")
def test_release_gate_respects_scope(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"scope": "full"}))
    mini.edit_trace(lambda d: d["trace"]["FR-02"].update({"acceptance": []}))
    _drop_fr02_tests(mini)
    core_code, core = run_json(TRACE, "--root", str(mini.root), "--release", "--scope", "core")
    full_code, full = run_json(TRACE, "--root", str(mini.root), "--release", "--scope", "full")
    assert core_code == 0, core["release_gaps"]
    assert full_code == 1
    assert _has(full["release_gaps"], "FR-02")


@pytest.mark.req("SDD-01", "SDD-11")
def test_release_gate_requires_approved_master(mini: MiniRepo, run_json: RunJson) -> None:
    manifest = json.loads(mini.read(MANIFEST))
    manifest["approved"] = False
    mini.write_json(MANIFEST, manifest)
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "Master revision is not approved")


@pytest.mark.req("SDD-11")
def test_release_gate_reports_missing_non_test_evidence(mini: MiniRepo, run_json: RunJson) -> None:
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"verification": ["review"]}))
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "FR-02: evidence missing")


def _evidence(mini: MiniRepo, **overrides: Any) -> dict[str, Any]:
    mini.write("docs/evidence/evidence-fr02.md", "# Review of FR-02\n\nAutomated agent review.\n")
    item: dict[str, Any] = {
        "kind": "review",
        "ref": "docs/evidence/evidence-fr02.md",
        "sha256": _digest("# Review of FR-02\n\nAutomated agent review.\n"),
        "recorded": "2026-12-20",
        "result": "pass",
        "by": "automated agent",
        "accepted": False,
    }
    item.update(overrides)
    return item


@pytest.mark.req("SDD-11")
def test_evidence_files_must_exist_and_keep_their_digest(mini: MiniRepo, run_json: RunJson) -> None:
    item = _evidence(mini)
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"evidence": [item]}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]

    mini.write("docs/evidence/evidence-fr02.md", "# Review of FR-02\n\nEdited afterwards.\n")
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1 and _has(report["errors"], "FR-02 evidence[0]", "sha256 drift")

    (mini.root / "docs/evidence/evidence-fr02.md").unlink()
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1 and _has(report["errors"], "FR-02 evidence[0]", "does not exist")


@pytest.mark.req("SDD-11")
def test_evidence_fields_are_validated_and_agents_cannot_accept(mini: MiniRepo, run_json: RunJson) -> None:
    bad = _evidence(mini, accepted=True, result="great", kind="vibes", reviewer="me")
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"evidence": [bad]}))
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "FR-02 evidence[0]", "cannot be accepted")
    assert _has(report["errors"], "FR-02 evidence[0]", "result must be one of")
    assert _has(report["errors"], "FR-02 evidence[0]", "kind must be one of")
    assert _has(report["errors"], "FR-02 evidence[0]", "unknown fields")


@pytest.mark.req("SDD-11")
def test_release_gate_needs_passing_evidence_accepted_by_a_maintainer(mini: MiniRepo, run_json: RunJson) -> None:
    pending = _evidence(mini)
    mini.edit_requirements(
        lambda d: d["requirements"]["FR-02"].update({"verification": ["review"], "evidence": [pending]})
    )
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "FR-02: evidence not accepted", "pass by automated agent (not accepted)")
    assert report["requirements"]["FR-02"]["coverage"] == "evidence_pending"

    failed = _evidence(mini, result="fail", by="maintainer:alex", accepted=True)
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"evidence": [failed]}))
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1 and _has(report["release_gaps"], "FR-02: evidence not accepted", "fail by maintainer:alex")

    accepted = _evidence(mini, by="maintainer:alex", accepted=True)
    mini.edit_requirements(lambda d: d["requirements"]["FR-02"].update({"evidence": [pending, accepted]}))
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert not _has(report["release_gaps"], "FR-02"), report["release_gaps"]
    assert report["requirements"]["FR-02"]["coverage"] == "evidence_accepted"


@pytest.mark.req("SDD-11")
def test_record_evidence_writes_a_digest_and_never_accepts(mini: MiniRepo, run_script: Any, run_json: RunJson) -> None:
    mini.write("docs/evidence/evidence-fr02.md", "# Review\n")
    before = mini.read("specs/requirements.yaml")
    proc = run_script(
        "scripts/spec/record_evidence.py", "--root", str(mini.root), "--id", "FR-02", "--kind", "review",
        "--ref", "docs/evidence/evidence-fr02.md", "--result", "partial", "--note", "pending maintainer acceptance",
        "--recorded", "2026-12-20",
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    (item,) = mini.load_yaml("specs/requirements.yaml")["requirements"]["FR-02"]["evidence"]
    assert item == {
        "kind": "review",
        "ref": "docs/evidence/evidence-fr02.md",
        "sha256": _digest("# Review\n"),
        "recorded": "2026-12-20",
        "result": "partial",
        "by": "automated agent",
        "accepted": False,
        "note": "pending maintainer acceptance",
    }
    after = mini.read("specs/requirements.yaml")
    assert len(after.splitlines()) == len(before.splitlines()) + 1, "only the FR-02 evidence field changes"
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]

    proc = run_script(
        "scripts/spec/record_evidence.py", "--root", str(mini.root), "--id", "FR-02", "--kind", "review",
        "--ref", "docs/evidence/evidence-fr02.md", "--result", "pass", "--replace",
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    items = mini.load_yaml("specs/requirements.yaml")["requirements"]["FR-02"]["evidence"]
    assert [i["result"] for i in items] == ["pass"], "--replace keeps one item per ref"
    missing = run_script(
        "scripts/spec/record_evidence.py", "--root", str(mini.root), "--id", "FR-02", "--kind", "review",
        "--ref", "docs/evidence/nope.md", "--result", "pass",
    )  # fmt: skip
    assert missing.returncode == 2


@pytest.mark.req("SDD-02", "SDD-11")
def test_trace_report_restates_the_release_gate_and_evidence_states(
    mini: MiniRepo, run_script: Any, run_json: RunJson
) -> None:
    pending = _evidence(mini)
    mini.edit_requirements(
        lambda d: d["requirements"]["FR-02"].update({"verification": ["review"], "evidence": [pending]})
    )
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    source = mini.write("trace.json", json.dumps(report))
    out = mini.root / "docs" / "evidence" / "evidence-traceability-report.md"
    proc = run_script("scripts/spec/trace_report.py", str(source), "--root", str(mini.root), "--out", str(out))
    assert proc.returncode == 0, proc.stderr
    text = out.read_text(encoding="utf-8")
    assert "| Master revision | `mini-1`, approved: `True` |" in text
    assert "scope `core`: **failed** (1 gap(s))" in text
    assert "* FR-02: evidence not accepted (pass by automated agent (not accepted))" in text
    assert "| FR-02 | core | review | evidence_pending | pending: pass by automated agent | Delete a project |" in text
    assert "| FR-02 | pass | automated agent | False | 2026-12-20 | `docs/evidence/evidence-fr02.md` |" in text
    assert "| FR | 2 | 1 | 0 | 1 | 1 | 0 |" in text

    broken = mini.write("broken.json", '{"ok": true}')
    bad = run_script("scripts/spec/trace_report.py", str(broken), "--root", str(mini.root))
    assert bad.returncode == 2 and "not a check_traceability.py --json report" in bad.stderr


# ----------------------------------------------------------------------------- check_contract_drift.py


@pytest.fixture
def drift_repo(tmp_path: Path) -> Path:
    root = tmp_path / "drift"
    shutil.copytree(REPO_ROOT / "schemas", root / "schemas")
    return root


@pytest.mark.req("SDD-04", "NFR-21")
def test_drift_check_accepts_identical_schemas(drift_repo: Path, run_json: RunJson) -> None:
    code, report = run_json(DRIFT, "--root", str(drift_repo))
    assert code == 0, report["errors"]
    assert report["schema_export"]["ok"] is True


@pytest.mark.req("SDD-04", "NFR-21")
def test_drift_check_detects_edited_schema(drift_repo: Path, run_json: RunJson) -> None:
    path = drift_repo / "schemas" / "case.v1.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["required"] = ["title"]
    path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    code, report = run_json(DRIFT, "--root", str(drift_repo))
    assert code == 1
    assert _has(report["errors"], "schema drift", "case.v1.json")


@pytest.mark.req("SDD-04", "NFR-21")
def test_drift_check_detects_orphan_schema(drift_repo: Path, run_json: RunJson) -> None:
    (drift_repo / "schemas" / "legacy-thing.v0.json").write_text("{}\n", encoding="utf-8", newline="\n")
    code, report = run_json(DRIFT, "--root", str(drift_repo), "--skip-export")
    assert code == 1
    assert report["orphan_schemas"] == ["legacy-thing.v0.json"]


@pytest.mark.req("SDD-04", "FR-21")
def test_drift_check_validates_example_documents(drift_repo: Path, samples_dir: Path, run_json: RunJson) -> None:
    examples = drift_repo / "examples" / "demo"
    examples.mkdir(parents=True)
    shutil.copy(samples_dir / "valid" / "oracle.yaml", examples / "oracle.yaml")
    shutil.copy(samples_dir / "valid" / "discovery-spec.yaml", examples / "discovery.yaml")
    code, report = run_json(DRIFT, "--root", str(drift_repo), "--skip-export")
    assert code == 0, report["errors"]
    assert {entry["file"] for entry in report["examples"]} == {
        "examples/demo/oracle.yaml",
        "examples/demo/discovery.yaml",
    }

    (examples / "oracle.yaml").write_text("oracle_id: broken\nexpected: 42\n", encoding="utf-8", newline="\n")
    code, report = run_json(DRIFT, "--root", str(drift_repo), "--skip-export")
    assert code == 1
    assert _has(report["errors"], "examples/demo/oracle.yaml", "domain model")


@pytest.mark.req("SDD-04", "FR-21")
def test_drift_check_validates_benchmark_oracles_and_invariant_lists(
    drift_repo: Path, samples_dir: Path, run_json: RunJson
) -> None:
    suite = drift_repo / "benchmarks" / "suites" / "mini-bench"
    (suite / "oracles").mkdir(parents=True)
    (suite / "invariants").mkdir()
    shutil.copy(samples_dir / "valid" / "oracle.yaml", suite / "oracles" / "case-a.yaml")
    invariants = [
        yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted((REPO_ROOT / "benchmarks" / "suites" / "discovery-bench" / "invariants").glob("*.yaml"))
    ]
    reviewed = [item for document in invariants for item in document][:2]
    (suite / "invariants" / "rules.yaml").write_text(yaml.safe_dump(reviewed), encoding="utf-8", newline="\n")
    code, report = run_json(DRIFT, "--root", str(drift_repo), "--skip-export")
    assert code == 0, report["errors"]
    assert {entry["file"] for entry in report["examples"]} == {
        "benchmarks/suites/mini-bench/oracles/case-a.yaml",
        "benchmarks/suites/mini-bench/invariants/rules.yaml",
    }

    broken = [reviewed[0], {"invariant_id": "broken", "version": "not-a-number"}]
    (suite / "invariants" / "rules.yaml").write_text(yaml.safe_dump(broken), encoding="utf-8", newline="\n")
    code, report = run_json(DRIFT, "--root", str(drift_repo), "--skip-export")
    assert code == 1
    assert _has(report["errors"], "benchmarks/suites/mini-bench/invariants/rules.yaml", "[1]", "domain model")
    assert not _has(report["errors"], "[0]")


# ----------------------------------------------------------------------------- analyze.py


def _junit(path: Path, outcomes: dict[str, str]) -> Path:
    """A pytest-style JUnit report: ``outcomes`` maps ``classname::name`` to passed/skipped/failure."""
    cases = []
    for key, outcome in outcomes.items():
        classname, _, name = key.partition("::")
        body = "" if outcome == "passed" else f'<{outcome} message="synthetic"/>'
        cases.append(f'<testcase classname="{classname}" name="{name}" time="0.01">{body}</testcase>')
    xml = (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" errors="0" failures="0" '
        f'skipped="0" tests="{len(cases)}" timestamp="2026-12-20T10:00:00" hostname="bctest-host">'
        + "".join(cases)
        + "</testsuite></testsuites>"
    )
    path.write_text(xml, encoding="utf-8", newline="\n")
    return path


MINI_PASSED = {
    "apps.api.tests.test_projects::test_create_project": "passed",
    "apps.api.tests.test_projects::test_delete_project[sqlite]": "passed",
}


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_reports_a_consistent_mini_repository(mini: MiniRepo, run_json: RunJson) -> None:
    code, report = run_json(ANALYZE, "--root", str(mini.root))
    assert code == 0, report
    feature = report["features"]["001-projects"]
    assert feature["errors"] == 0
    # Without test results a traced test is not a passing test: the task cannot be derived done.
    assert feature["tasks"]["PROJ-01"] == {
        "recorded": "planned",
        "derived": "in_progress",
        "unproven": ["FR-01", "FR-02", "T-01"],
    }
    assert any("Test selectors (traceability)" in f["message"] for f in feature["findings"])


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_derives_done_only_from_passing_results(mini: MiniRepo, run_json: RunJson, tmp_path: Path) -> None:
    passed = _junit(tmp_path / "passed.xml", MINI_PASSED)
    code, report = run_json(ANALYZE, "--root", str(mini.root), "--results", str(passed))
    assert code == 0, report
    assert report["features"]["001-projects"]["tasks"]["PROJ-01"]["derived"] == "done"
    assert report["results"][0]["passed"] == 2
    assert "hostname" not in report["results"][0]

    skipped = _junit(
        tmp_path / "skipped.xml",
        {**MINI_PASSED, "apps.api.tests.test_projects::test_delete_project[sqlite]": "skipped"},
    )
    code, report = run_json(ANALYZE, "--root", str(mini.root), "--results", str(skipped))
    task = report["features"]["001-projects"]["tasks"]["PROJ-01"]
    assert task["derived"] == "in_progress"
    assert task["unproven"] == ["FR-02"]  # only the skipped test proves FR-02 (the TS test was not run)


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_counts_package_tests_for_tasks_naming_source_files(
    mini: MiniRepo, run_json: RunJson, tmp_path: Path
) -> None:
    mini.write("apps/api/src/bugclone_api/projects.py", "PROJECTS: dict[str, str] = {}\n")
    mini.write(
        "specs/001-projects/tasks.md",
        TASKS_MD.replace("- **Files:** apps/api/", "- **Files:** apps/api/src/bugclone_api/projects.py"),
    )
    passed = _junit(tmp_path / "passed.xml", MINI_PASSED)
    code, report = run_json(ANALYZE, "--root", str(mini.root), "--results", str(passed))
    assert code == 0, report
    assert report["features"]["001-projects"]["tasks"]["PROJ-01"]["derived"] == "done"


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_flags_unproven_done_tasks_and_inconsistent_artifacts(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("specs/001-projects/tasks.md", TASKS_MD.replace("**Status:** planned", "**Status:** done"))
    mini.write(
        "specs/001-projects/plan.md",
        PLAN_MD.replace(
            "- [x] Contracts reviewed.",
            "- [x] Every requirement in the spec front matter is covered by at least one task.",
        ),
    )
    mini.edit_trace(lambda d: d["trace"]["FR-02"].update({"features": ["002-other"]}))
    code, report = run_json(ANALYZE, "--root", str(mini.root))
    assert code == 1
    messages = [f["message"] for f in report["features"]["001-projects"]["findings"] if f["severity"] == "error"]
    assert _has(messages, "PROJ-01 is recorded done", "FR-01")
    assert _has(messages, "FR-02 is declared by the spec but not mapped to 001-projects")

    mini.write("specs/001-projects/tasks.md", TASKS_MD.replace("FR-01, FR-02, T-01", "FR-01, T-01"))
    code, report = run_json(ANALYZE, "--root", str(mini.root))
    messages = [f["message"] for f in report["features"]["001-projects"]["findings"] if f["severity"] == "error"]
    assert _has(messages, "checked item fails its criterion", "FR-02")


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_writes_records_and_task_evidence_and_detects_stale_records(
    mini: MiniRepo, run_script: Any, run_json: RunJson, tmp_path: Path
) -> None:
    mini.write(
        "specs/001-projects/plan.md",
        PLAN_MD.replace(
            "- [x] Contracts reviewed.",
            "- [x] Every requirement in the spec front matter is covered by at least one task.\n"
            "- [x] Acceptance groups are mapped in `specs/traceability.yaml`.\n"
            "- [ ] Contracts reviewed.",
        ),
    )
    passed = _junit(tmp_path / "passed.xml", MINI_PASSED)
    saved = tmp_path / "results.json"
    proc = run_script(
        ANALYZE,
        "--root",
        str(mini.root),
        "--results",
        str(passed),
        "--results-ref",
        "docs/evidence/run.md",
        "--save-results",
        str(saved),
        "--update-tasks",
        "--write",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = mini.read("specs/001-projects/analyze.md")
    assert record.startswith("---\nfeature: 001-projects\ngenerated_by: scripts/spec/analyze.py\n")
    assert "not a maintainer review" in record and "docs/evidence/run.md" in record
    tasks = mini.read("specs/001-projects/tasks.md")
    assert "- **Status:** done\n- **Evidence:** every listed ID has a passing test" in tasks
    assert "apps/api/tests/test_projects.py::test_create_project" in tasks
    assert "\nstatus: implemented\n" in mini.read("specs/001-projects/spec.md")  # its only task is done
    assert json.loads(saved.read_text(encoding="utf-8"))["passed"] == sorted(
        ["apps.api.tests.test_projects::test_create_project", "apps.api.tests.test_projects::test_delete_project"]
    )
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]

    plan = mini.read("specs/001-projects/plan.md")
    assert plan.count("(checked by `scripts/spec/analyze.py`") == 2  # both automated items hold

    # Re-running from the saved results is idempotent, and --check accepts the current records.
    for _ in range(2):
        again = run_script(
            ANALYZE,
            "--root",
            str(mini.root),
            "--results",
            str(saved),
            "--results-ref",
            "docs/evidence/run.md",
            "--update-tasks",
            "--write",
        )
        assert again.returncode == 0, again.stdout + again.stderr
    assert mini.read("specs/001-projects/tasks.md") == tasks
    assert mini.read("specs/001-projects/plan.md") == plan
    assert mini.read("specs/001-projects/analyze.md") == record
    code, report = run_json(ANALYZE, "--root", str(mini.root), "--check")
    assert code == 0 and report["stale"] == []
    # Without results a done task is accepted only with its evidence line.
    mini.write("specs/001-projects/tasks.md", re.sub(r"- \*\*Evidence:\*\*.*\n", "", tasks))
    code, report = run_json(ANALYZE, "--root", str(mini.root))
    assert code == 1
    assert _has(
        [f["message"] for f in report["features"]["001-projects"]["findings"]], "without an '- **Evidence:**' line"
    )
    mini.write("specs/001-projects/tasks.md", tasks)

    mini.write("specs/001-projects/spec.md", SPEC_MD.replace("Billing.", "Billing and invoicing."))
    code, report = run_json(ANALYZE, "--root", str(mini.root), "--check")
    assert code == 1
    assert report["stale"] == ["specs/001-projects/analyze.md is out of date (inputs changed)"]
    missing = run_script(ANALYZE, "--root", str(mini.root), "--results", str(tmp_path / "absent.xml"))
    assert missing.returncode == 2 and "not found" in missing.stderr


@pytest.mark.req("SDD-03", "SDD-10")
def test_analyze_reads_vitest_junit_and_cargo_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "spec"))
    analyze = importlib.import_module("analyze")
    vitest = tmp_path / "vitest.xml"
    vitest.write_text(
        '<?xml version="1.0" encoding="UTF-8" ?><testsuites name="vitest tests" tests="2">'
        '<testsuite name="tests/projects.test.ts" timestamp="2026-12-20T10:00:00" tests="2">'
        '<testcase classname="tests/projects.test.ts" name="[FR-02, T-01] deletes a project" time="0.01"/>'
        '<testcase classname="tests/projects.test.ts" name="[T-01] denied" time="0.01">'
        '<failure message="synthetic"/></testcase></testsuite></testsuites>',
        encoding="utf-8",
    )
    cargo = tmp_path / "cargo.txt"
    cargo.write_text(
        "running 2 tests\ntest tests::creates_project ... ok\ntest tests::deletes_project ... FAILED\n",
        encoding="utf-8",
    )
    results = analyze.load_results([], [("apps/web", vitest)], [("packages/engine-rs", cargo)])
    assert [(s["passed"], s["failures"]) for s in results.sources] == [(1, 1), (1, 1)]
    ts_node = "apps/web/tests/projects.test.ts:3 [FR-02, T-01] deletes a project"
    assert analyze._passing(ts_node, results, {})
    assert not analyze._passing("apps/web/tests/projects.test.ts:5 [T-01] denied", results, {})
    assert not analyze._passing("apps/other/tests/projects.test.ts:3 [FR-02, T-01] deletes a project", results, {})
    assert analyze._passing("packages/engine-rs/src/lib.rs::creates_project", results, {})
    assert not analyze._passing("packages/engine-rs/src/lib.rs::deletes_project", results, {})
    assert not analyze._passing("packages/other-rs/src/lib.rs::creates_project", results, {})
    sys.modules.pop("analyze", None)


MAINTAINER = "scripts/spec/maintainer.py"


@pytest.mark.req("SDD-01")
def test_maintainer_approves_the_revision_and_records_sdd01(mini: MiniRepo, run_script: Any, run_json: RunJson) -> None:
    manifest = json.loads(mini.read(MANIFEST))
    manifest["approved"] = False
    mini.write_json(MANIFEST, manifest)
    mini.edit_requirements(
        lambda d: d["requirements"].update(
            {"SDD-01": {**d["requirements"]["FR-01"], "verification": ["inspection", "review"]}}
        )
    )
    refused = run_script(MAINTAINER, "approve-revision", "--root", str(mini.root), "--maintainer", "automated agent")
    assert refused.returncode == 2 and "maintainer" in refused.stderr

    proc = run_script(
        MAINTAINER, "approve-revision", "--root", str(mini.root), "--maintainer", "alex", "--date", "2026-12-21"
    )
    assert proc.returncode == 0, proc.stderr
    approved = json.loads(mini.read(MANIFEST))
    assert approved["approved"] is True
    assert approved["approved_by"] == "maintainer:alex"
    assert approved["approved_at"] == "2026-12-21"
    assert approved["constitution"] == {
        "path": ".specify/memory/constitution.md",
        "sha256": _digest("# Constitution\n\nTests first.\n"),
    }
    (item,) = mini.load_yaml("specs/requirements.yaml")["requirements"]["SDD-01"]["evidence"]
    assert item["ref"] == MANIFEST
    assert item["by"] == "maintainer:alex" and item["accepted"] is True and item["result"] == "pass"
    assert item["sha256"] == _digest(mini.read(MANIFEST))


@pytest.mark.req("SDD-01", "SDD-09")
def test_maintainer_cannot_approve_a_changed_master(mini: MiniRepo, run_script: Any) -> None:
    mini.write(MASTER_PATH, MASTER + "\nA silent edit.\n")
    proc = run_script(MAINTAINER, "approve-revision", "--root", str(mini.root), "--maintainer", "alex")
    assert proc.returncode == 2
    assert "re-baseline" in proc.stderr
    assert json.loads(mini.read(MANIFEST))["approved"] is True  # untouched


@pytest.mark.req("SDD-11")
def test_maintainer_accepts_only_current_passing_evidence(mini: MiniRepo, run_script: Any, run_json: RunJson) -> None:
    mini.write("docs/evidence/pass.md", "# Pass\n")
    mini.write("docs/evidence/partial.md", "# Partial\n")
    for ref, result in (("docs/evidence/pass.md", "pass"), ("docs/evidence/partial.md", "partial")):
        proc = run_script(
            "scripts/spec/record_evidence.py", "--root", str(mini.root), "--id", "FR-02", "--kind", "review",
            "--ref", ref, "--result", result,
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr

    pending = run_script(MAINTAINER, "pending", "--root", str(mini.root))
    assert pending.returncode == 0 and "FR-02" in pending.stdout and "docs/evidence/pass.md" in pending.stdout
    assert "docs/evidence/partial.md" not in pending.stdout

    partial = run_script(
        MAINTAINER, "accept", "--root", str(mini.root), "--maintainer", "alex", "--id", "FR-02",
        "--ref", "docs/evidence/partial.md",
    )  # fmt: skip
    assert partial.returncode == 2 and "only passing evidence" in partial.stderr

    mini.write("docs/evidence/pass.md", "# Pass, edited later\n")
    drift = run_script(
        MAINTAINER, "accept", "--root", str(mini.root), "--maintainer", "alex", "--id", "FR-02",
        "--ref", "docs/evidence/pass.md",
    )  # fmt: skip
    assert drift.returncode == 2 and "changed after it was recorded" in drift.stderr
    mini.write("docs/evidence/pass.md", "# Pass\n")

    for _ in range(2):  # the second run is a no-op
        proc = run_script(
            MAINTAINER, "accept", "--root", str(mini.root), "--maintainer", "alex", "--id", "FR-02",
            "--ref", "docs/evidence/pass.md", "--date", "2026-12-21",
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr
    items = mini.load_yaml("specs/requirements.yaml")["requirements"]["FR-02"]["evidence"]
    accepted = [i for i in items if i.get("accepted")]
    assert len(items) == 3 and len(accepted) == 1
    assert accepted[0]["by"] == "maintainer:alex" and accepted[0]["ref"] == "docs/evidence/pass.md"
    assert items[0]["by"] == "automated agent" and items[0]["accepted"] is False, "the agent's item is kept"
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]


@pytest.mark.req("SDD-09")
def test_maintainer_confirms_the_decision_register(mini: MiniRepo, run_script: Any) -> None:
    mini.write(
        DECISIONS_PATH,
        "# Decisions\n\n| ID | Level | Decision |\n|---|---|---|\n| DEC-001 | D1 | One. |\n| DEC-002 | D1 | Two. |\n\n"
        "## Change log\n\n| Date | Change |\n|---|---|\n| 2026-12-20 | Initial register. |\n",
    )
    mini.write("docs/adr/0001-first.md", "# ADR 0001\n\n* **Status:** accepted\n")
    proc = run_script(
        MAINTAINER, "confirm-decisions", "--root", str(mini.root), "--maintainer", "alex", "--date", "2026-12-21"
    )
    assert proc.returncode == 0, proc.stderr
    text = mini.read(DECISIONS_PATH)
    assert text.endswith(
        "| 2026-12-21 | Maintainer alex confirmed decisions DEC-001, DEC-002 and ADRs 0001 (SDD-09, Master §20.7). |\n"
    )
    record = json.loads(mini.read(CONFIRMATIONS))
    assert record["confirmations"] == [
        {
            "date": "2026-12-21",
            "maintainer": "alex",
            "decisions": ["DEC-001", "DEC-002"],
            "adrs": ["0001"],
            "change_log": text.rstrip("\n").rsplit("\n", 1)[-1],
        }
    ]
    again = run_script(
        MAINTAINER, "confirm-decisions", "--root", str(mini.root), "--maintainer", "alex", "--date", "2026-12-21"
    )
    assert again.returncode == 0 and len(json.loads(mini.read(CONFIRMATIONS))["confirmations"]) == 1


@pytest.mark.req("SDD-01", "SDD-09")
def test_maintainer_needs_the_internal_specification(mini: MiniRepo, run_script: Any) -> None:
    mini.drop_internal()
    for command in ("approve-revision", "confirm-decisions"):
        proc = run_script(MAINTAINER, command, "--root", str(mini.root), "--maintainer", "alex")
        assert proc.returncode == 2, (command, proc.stdout)
        assert "internal specification not available" in proc.stderr
    assert json.loads(mini.read(MANIFEST))["approved"] is True  # untouched
    assert json.loads(mini.read(CONFIRMATIONS))["confirmations"] == []


# ----------------------------------------------------------------------------- public mode (no internal specification)


@pytest.mark.req("SDD-01", "SDD-02", "SDD-08")
def test_validate_without_internal_skips_master_checks_and_runs_the_rest(mini: MiniRepo, run_json: RunJson) -> None:
    mini.drop_internal()
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 0, report["errors"]
    assert report["skipped"] and all("internal specification not available" in s for s in report["skipped"])
    assert _has(report["skipped"], "Master")
    assert report["summary"]["master_ids"] is None
    assert report["summary"]["requirements"] == 3 and report["summary"]["traced"] == 3

    mini.edit_trace(lambda d: d["trace"].pop("T-01"))  # structural checks still run without the Master
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "T-01 has no trace entry")


@pytest.mark.req("SDD-01", "SDD-08")
def test_validate_compares_the_public_manifest_with_requirements_without_internal(
    mini: MiniRepo, run_json: RunJson
) -> None:
    mini.drop_internal()
    manifest = json.loads(mini.read(MANIFEST))
    manifest["sha256"] = "0" * 64
    mini.write_json(MANIFEST, manifest)
    code, report = run_json(VALIDATE, "--root", str(mini.root))
    assert code == 1
    assert _has(report["errors"], "master.sha256 differs from the revision manifest")


@pytest.mark.req("SDD-01", "SDD-08")
def test_validate_finds_the_internal_specification_through_the_environment(
    mini: MiniRepo, run_json: RunJson, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "kitchen"
    shutil.move(str(mini.root / INTERNAL), str(elsewhere))
    mini.edit_requirements(lambda d: d["requirements"].pop("FR-02"))
    _, skipped = run_json(VALIDATE, "--root", str(mini.root))
    assert _has(skipped["skipped"], "Master")
    assert not _has(skipped["errors"], "Master ID FR-02")
    code, report = run_json(VALIDATE, "--root", str(mini.root), env={"BUGCLONE_INTERNAL_DIR": str(elsewhere)})
    assert code == 1 and report["skipped"] == []
    assert _has(report["errors"], "Master ID FR-02", "is missing")


@pytest.mark.req("SDD-01", "SDD-11")
def test_release_gate_without_internal_uses_the_public_approval_records(mini: MiniRepo, run_json: RunJson) -> None:
    mini.drop_internal()
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 0, report["release_gaps"]
    assert _has(report["skipped"], "Master digest", "internal specification not available")
    manifest = json.loads(mini.read(MANIFEST))
    manifest["approved"] = False
    mini.write_json(MANIFEST, manifest)
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "Master revision is not approved", MANIFEST)


@pytest.mark.req("SDD-01", "SDD-11")
def test_release_gate_verifies_the_master_digest_when_internal_is_present(mini: MiniRepo, run_json: RunJson) -> None:
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 0 and report["skipped"] == []
    mini.write(MASTER_PATH, MASTER + "\nA silent edit.\n")
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "Master", "differs from the approved revision manifest")


@pytest.mark.req("SDD-09", "SDD-11")
def test_release_gate_requires_confirmed_decisions_and_adrs(mini: MiniRepo, run_json: RunJson) -> None:
    mini.write("docs/adr/0001-first.md", "# ADR 0001\n")
    mini.write(DECISIONS_PATH, "# Decisions\n\n| ID | Level | Decision |\n|---|---|---|\n| DEC-001 | D1 | One. |\n")
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], "ADR 0001", "not confirmed")
    assert _has(report["release_gaps"], "DEC-001", "not confirmed")

    record = {"date": "2026-12-21", "maintainer": "alex", "decisions": [], "adrs": ["0001"], "change_log": "row"}
    mini.write_json(CONFIRMATIONS, {"schema_version": "bugclone.decision-confirmations.v1", "confirmations": [record]})
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1 and not _has(report["release_gaps"], "ADR 0001")
    assert _has(report["release_gaps"], "DEC-001", "not confirmed")
    assert _has(report["release_gaps"], "2026-12-21", "not found in the change log")
    mini.drop_internal()  # public mode: the ADRs are checked, the register is not available
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 0, report["release_gaps"]
    assert _has(report["skipped"], "decision register")

    (mini.root / CONFIRMATIONS).unlink()
    code, report = run_json(TRACE, "--root", str(mini.root), "--release")
    assert code == 1
    assert _has(report["release_gaps"], CONFIRMATIONS)
