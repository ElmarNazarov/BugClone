# SPDX-License-Identifier: Apache-2.0
"""The SOURCE_INCLUDED example: a demo whose source the export leak gate lets through (Master §17, T-32).

The bundled demos read a credential into a variable named after it, which the gate's detectors block
(a maintainer decision, Master §20.7); ``examples/demo-source-included`` avoids those patterns so a
SOURCE_INCLUDED capsule can be built and replayed. These tests keep it that way without Docker; the
capsule-replay workflow runs the case end to end.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

from bugclone_adapter_sdk.app_manifest import load_app_manifest
from bugclone_domain.enums import ExportGate
from bugclone_orchestrator.workflow.packaging import source_archive
from bugclone_privacy.gate import leak_gate

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "examples" / "demo-source-included"


@pytest.mark.req("FR-36", "T-32")
def test_the_example_source_archive_passes_the_export_leak_gate() -> None:
    archive = source_archive(EXAMPLE)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        names = set(tar.getnames())
    assert {"revenue_report/db.py", "bugclone.app.yaml", "oracle.yaml"} <= names
    report = leak_gate({"app/source.tar.gz": archive})
    assert report.gate == ExportGate.PASSED, [(f.kind.value, f.location) for f in report.findings]


@pytest.mark.req("FR-36", "T-32")
def test_the_example_reads_its_database_url_from_the_launcher_and_ships_no_compose_file() -> None:
    manifest = load_app_manifest(EXAMPLE / "bugclone.app.yaml")
    assert manifest.name == "demo-source-included"
    report = next(s for s in manifest.services if s.name == "report")
    assert report.env_keys == ["DATABASE_URL"] and not report.env
    assert not (EXAMPLE / "compose.yaml").exists()


@pytest.mark.req("FR-48", "T-32")
def test_the_demo_runner_and_repository_setup_know_the_case(scripts: tuple[ModuleType, ModuleType]) -> None:
    _stack, run_demo = scripts
    case = run_demo.CASES["demo-source-included"]
    assert case.directory == EXAMPLE and case.oracle_path.is_file()
    assert case.default_plan == "approved-oracle"
    assert json.loads((EXAMPLE / "reference" / "trigger.json").read_text(encoding="utf-8"))
    setup = (REPO_ROOT / "scripts" / "demo" / "setup_demo_repos.py").read_text(encoding="utf-8")
    assert '"demo-source-included"' in setup
