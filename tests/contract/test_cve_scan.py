# SPDX-License-Identifier: Apache-2.0
"""Vulnerability scan contract (NFR-26): ``scripts/spec/cve_scan.py``.

No scanner or network is contacted: the subprocess runner and the OSV client are replaced with
canned outputs shaped like pip-audit, pnpm audit and cargo audit JSON.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def scan() -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "spec"))
    try:
        return importlib.import_module("cve_scan")
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts" / "spec"))


class FakeOsv:
    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self.records = records

    def get(self, vuln_id: str) -> dict[str, Any] | None:
        return self.records.get(vuln_id)


@pytest.mark.req("NFR-26")
@pytest.mark.parametrize(
    ("vector", "score"),
    [
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0),
        ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 5.5),
        ("CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N", 3.1),
        ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H", 7.5),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
    ],
)
def test_cvss3_base_scores_match_the_specification(scan: ModuleType, vector: str, score: float) -> None:
    assert scan.cvss3_base_score(vector) == score


@pytest.mark.req("NFR-26")
def test_severity_mapping_and_malformed_vectors(scan: ModuleType) -> None:
    assert scan.cvss3_base_score("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N") is None
    assert scan.cvss3_base_score("CVSS:3.1/AV:X") is None
    assert [scan.severity_from_score(s) for s in (9.0, 7.0, 4.0, 0.1, 0.0)] == [
        "CRITICAL",
        "HIGH",
        "MODERATE",
        "LOW",
        "UNRATED",
    ]
    assert scan.normalize_rating("medium") == "MODERATE" and scan.normalize_rating("weird") == "UNRATED"


@pytest.mark.req("NFR-26")
def test_ratings_prefer_the_github_alias_then_cvss3(scan: ModuleType) -> None:
    osv = scan.OsvClient()
    fake = FakeOsv(
        {
            "GHSA-aaaa-bbbb-cccc": {"database_specific": {"severity": "HIGH"}},
            "RUSTSEC-2026-0001": {
                "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]
            },
        }
    )
    osv.get = fake.get  # type: ignore[method-assign]
    aliased = scan.Advisory("pypi", "p", "1", "PYSEC-1", aliases=["GHSA-aaaa-bbbb-cccc"])
    osv.rate(aliased)
    assert aliased.severity == "HIGH" and "GHSA-aaaa-bbbb-cccc" in aliased.severity_source
    vector_only = scan.Advisory("cargo", "c", "1", "RUSTSEC-2026-0001")
    osv.rate(vector_only)
    assert vector_only.severity == "CRITICAL" and vector_only.severity_source.startswith("CVSS 9.8")
    unrated = scan.Advisory("cargo", "c", "1", "RUSTSEC-2026-0002")
    osv.rate(unrated)
    assert unrated.severity == "UNRATED"


@pytest.mark.req("NFR-26")
def test_advisories_reported_under_several_ids_are_counted_once(scan: ModuleType) -> None:
    advisories = [
        scan.Advisory("pypi", "pillow", "12.3.0", "PYSEC-2026-1", aliases=["CVE-2026-1", "GHSA-x"]),
        scan.Advisory("pypi", "Pillow", "12.3.0", "CVE-2026-1", aliases=["PYSEC-2026-1"]),
        scan.Advisory("pypi", "pillow", "12.3.0", "PYSEC-2026-2"),
    ]
    assert [a.id for a in scan.dedupe(advisories)] == ["PYSEC-2026-1", "PYSEC-2026-2"]


@pytest.mark.req("NFR-26")
def test_blocked_scans_are_never_reported_clean(scan: ModuleType) -> None:
    ok = scan.ScanResult("npm", status="OK")
    blocked = scan.ScanResult("cargo", status="BLOCKED", reason="Docker is not available")
    assert scan.exit_code([ok]) == scan.EXIT_OK
    assert scan.exit_code([ok, blocked]) == scan.EXIT_BLOCKED
    high_dev = scan.ScanResult("npm", status="OK", advisories=[scan.Advisory("npm", "x", "1", "G", severity="HIGH")])
    assert scan.exit_code([high_dev]) == scan.EXIT_OK, "dev-only advisories do not block a release"
    high_dev.advisories[0].scope = "runtime"
    assert scan.exit_code([high_dev]) == scan.EXIT_FINDINGS
    text = scan.render_markdown([ok, blocked], "2026-01-01T00:00:00+00:00", 3)
    assert "| cargo | BLOCKED |" in text and "Docker is not available" in text


@pytest.mark.req("NFR-26")
def test_pnpm_audit_output_is_parsed_with_scopes(
    scan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_json = {
        "advisories": {
            "1": {
                "module_name": "css-what",
                "severity": "moderate",
                "github_advisory_id": "GHSA-4x64-245j-54h4",
                "cves": ["CVE-2026-141401"],
                "patched_versions": ">=8.1.0",
                "title": "ReDoS",
                "findings": [{"version": "6.2.2", "paths": ["apps__x>addons-linter>css-what"]}],
            }
        },
        "metadata": {"totalDependencies": 755},
    }

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        out = "10.0.0" if argv[-1] == "--version" else json.dumps(audit_json)
        return subprocess.CompletedProcess(argv, 1, out, "")

    monkeypatch.setattr(scan, "_run", fake_run)
    monkeypatch.setattr(scan.shutil, "which", lambda name: f"/usr/bin/{name}")
    result = scan.scan_js(tmp_path, tmp_path, scan.OsvClient(), {"npm:css-what@6.2.2": "dev"})
    assert result.status == "OK" and result.packages_scanned == 755
    (adv,) = result.advisories
    assert (adv.package, adv.version, adv.id, adv.severity, adv.scope) == (
        "css-what",
        "6.2.2",
        "GHSA-4x64-245j-54h4",
        "MODERATE",
        "dev",
    )
    assert (
        json.loads((tmp_path / "pnpm-audit.json").read_text(encoding="utf-8"))["metadata"]["totalDependencies"] == 755
    )


@pytest.mark.req("NFR-26")
def test_unreachable_registry_blocks_the_js_scan(
    scan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan, "_run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "ERR_PNPM_AUDIT", ""))
    monkeypatch.setattr(scan.shutil, "which", lambda name: f"/usr/bin/{name}")
    result = scan.scan_js(tmp_path, tmp_path, scan.OsvClient(), {})
    assert result.status == "BLOCKED" and "no JSON" in result.reason


@pytest.mark.req("NFR-26")
def test_cargo_audit_output_is_parsed_and_rated(
    scan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = {
        "database": {"advisory-count": 900, "last-commit": "0123456789abcdef", "last-updated": "2026-12-19"},
        "lockfile": {"dependency-count": 68},
        "vulnerabilities": {
            "found": True,
            "count": 1,
            "list": [
                {
                    "advisory": {
                        "id": "RUSTSEC-2026-0001",
                        "aliases": [],
                        "title": "t",
                        "cvss": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H",
                    },
                    "versions": {"patched": [">=1.2.3"]},
                    "package": {"name": "serde", "version": "1.0.0"},
                }
            ],
        },
        "warnings": {
            "unmaintained": [
                {
                    "advisory": {"id": "RUSTSEC-2026-0009", "title": "gone"},
                    "package": {"name": "old", "version": "0.1.0"},
                }
            ]
        },
    }
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[1] == "run":
            return subprocess.CompletedProcess(argv, 1, json.dumps(report), "cargo-audit-audit 0.23.0\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(scan, "_run", fake_run)
    monkeypatch.setattr(scan.shutil, "which", lambda name: f"/usr/bin/{name}")
    osv = scan.OsvClient()
    osv.get = FakeOsv({}).get  # type: ignore[method-assign]
    result = scan.scan_rust(
        tmp_path, tmp_path, osv, "rust:1.92-slim-trixie", "0.23.0", {"cargo:serde@1.0.0": "runtime"}
    )
    assert result.status == "OK" and result.packages_scanned == 68 and "900 advisories" in result.database
    vuln, warning = result.advisories
    assert (vuln.id, vuln.severity, vuln.scope, vuln.fixed_in) == ("RUSTSEC-2026-0001", "HIGH", "runtime", [">=1.2.3"])
    assert warning.severity == "UNRATED" and "unmaintained" in warning.severity_source
    run = next(c for c in calls if c[1] == "run")
    assert "--rm" in run and any(a.endswith(":/scan/Cargo.lock:ro") for a in run), "lockfile mounted read-only"
    assert any(c[1:3] == ["rm", "-f"] for c in calls), "the bctest container is removed"
    bad = scan.scan_rust(tmp_path, tmp_path, osv, "rust:1.92-slim-trixie", "1; rm -rf /", {})
    assert bad.status == "BLOCKED" and "invalid cargo-audit version" in bad.reason


@pytest.mark.req("NFR-26")
def test_unreadable_advisory_database_blocks_the_rust_scan_with_the_tool_error(
    scan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = "cargo-audit 0.21.2\nerror: error loading advisory database: parse error: unsupported CVSS version: 4.0\n"

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1] == "run":
            return subprocess.CompletedProcess(argv, 1, "", stderr)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(scan, "_run", fake_run)
    monkeypatch.setattr(scan.shutil, "which", lambda name: f"/usr/bin/{name}")
    result = scan.scan_rust(tmp_path, tmp_path, scan.OsvClient(), "rust:1.92-slim-trixie", "0.21.2", {})
    assert result.status == "BLOCKED" and result.packages_scanned == 0 and not result.advisories
    assert "unsupported CVSS version: 4.0" in result.reason


@pytest.mark.req("NFR-26")
def test_a_relative_output_directory_is_resolved_before_the_scanners_change_directory(
    scan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []

    def fake_python(root: Path, out: Path, osv: Any, version: str, scopes: dict[str, str]) -> Any:
        seen.append(out)
        result = scan.ScanResult("pypi", tool="pip-audit", database="OSV")
        result.reason = "not run in this test"
        return result

    monkeypatch.setattr(scan, "scan_python", fake_python)
    monkeypatch.setattr(scan, "scope_index", lambda root: {})
    monkeypatch.chdir(tmp_path)
    assert scan.main(["--root", str(tmp_path), "--out", "evidence/cve", "--only", "python"]) == 3
    assert seen == [(tmp_path / "evidence" / "cve").resolve()] and seen[0].is_absolute()
    summary = json.loads((tmp_path / "evidence" / "cve" / "cve-scan-summary.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == 3 and summary["results"][0]["status"] == "BLOCKED"
