# SPDX-License-Identifier: Apache-2.0
"""Dependency-audit gate contract (NFR-26): ``scripts/dev/pip_audit_gate.py``.

The gate reads pip-audit JSON and the accepted-advisory file ``security/pip-audit-exceptions.toml``.
An advisory passes only while an unexpired entry names it for that exact package version and no fixed
release exists. No scanner or network is contacted.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
import tomllib
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EXCEPTIONS = REPO_ROOT / "security" / "pip-audit-exceptions.toml"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "dev"))
    try:
        return importlib.import_module("pip_audit_gate")
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts" / "dev"))


def _report(*deps: dict[str, Any]) -> dict[str, Any]:
    return {"dependencies": list(deps), "fixes": []}


def _dep(name: str, version: str, *vulns: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "version": version, "vulns": list(vulns)}


def _vuln(vid: str, aliases: list[str] | None = None, fixes: list[str] | None = None) -> dict[str, Any]:
    return {"id": vid, "aliases": aliases or [], "fix_versions": fixes or [], "description": "synthetic"}


def _entry(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "CVE-2099-0001",
        "aliases": ["GHSA-aaaa-bbbb-cccc"],
        "package": "examplepkg",
        "versions": ["1.0.0"],
        "expires": "2099-02-01",
        "reason": "synthetic",
        "mitigation": "synthetic",
    }
    base.update(over)
    return base


@pytest.mark.req("NFR-26")
def test_clean_report_passes(gate: ModuleType) -> None:
    result = gate.evaluate(_report(_dep("examplepkg", "1.0.0")), [], date(2099, 1, 1))
    assert result.ok
    assert result.failures == []


@pytest.mark.req("NFR-26")
def test_unaccepted_advisory_fails(gate: ModuleType) -> None:
    report = _report(_dep("examplepkg", "1.0.0", _vuln("CVE-2099-0002")))
    result = gate.evaluate(report, [_entry()], date(2099, 1, 1))
    assert not result.ok
    assert any("CVE-2099-0002" in f for f in result.failures)


@pytest.mark.req("NFR-26")
def test_accepted_advisory_without_fix_passes_until_expiry(gate: ModuleType) -> None:
    report = _report(_dep("examplepkg", "1.0.0", _vuln("CVE-2099-0001", ["GHSA-aaaa-bbbb-cccc"])))
    assert gate.evaluate(report, [_entry()], date(2099, 2, 1)).ok
    expired = gate.evaluate(report, [_entry()], date(2099, 2, 2))
    assert not expired.ok
    assert any("expired" in f for f in expired.failures)


@pytest.mark.req("NFR-26")
def test_accepted_advisory_matches_by_alias(gate: ModuleType) -> None:
    report = _report(_dep("examplepkg", "1.0.0", _vuln("PYSEC-2099-1", ["GHSA-aaaa-bbbb-cccc"])))
    assert gate.evaluate(report, [_entry()], date(2099, 1, 1)).ok


@pytest.mark.req("NFR-26")
def test_fixed_release_reopens_accepted_advisory(gate: ModuleType) -> None:
    report = _report(_dep("examplepkg", "1.0.0", _vuln("CVE-2099-0001", fixes=["1.0.1"])))
    result = gate.evaluate(report, [_entry()], date(2099, 1, 1))
    assert not result.ok
    assert any("1.0.1" in f for f in result.failures)


@pytest.mark.req("NFR-26")
def test_acceptance_is_limited_to_the_named_package_version(gate: ModuleType) -> None:
    other_version = _report(_dep("examplepkg", "1.0.1", _vuln("CVE-2099-0001")))
    assert not gate.evaluate(other_version, [_entry()], date(2099, 1, 1)).ok
    other_package = _report(_dep("otherpkg", "1.0.0", _vuln("CVE-2099-0001")))
    assert not gate.evaluate(other_package, [_entry()], date(2099, 1, 1)).ok


@pytest.mark.req("NFR-26")
def test_unused_entry_is_reported_as_stale(gate: ModuleType) -> None:
    result = gate.evaluate(_report(_dep("examplepkg", "1.0.0")), [_entry()], date(2099, 1, 1))
    assert result.ok
    assert any("CVE-2099-0001" in w for w in result.warnings)


@pytest.mark.req("NFR-26")
def test_malformed_entries_are_rejected(gate: ModuleType) -> None:
    for broken in (_entry(expires=""), _entry(mitigation=""), _entry(versions=[]), _entry(package="")):
        with pytest.raises(gate.GateError):
            gate.validate_entries([broken])
    with pytest.raises(gate.GateError):
        gate.validate_entries([_entry(expires="2099-06-01")], today=date(2099, 1, 1), max_days=45)


@pytest.mark.req("NFR-26")
def test_missing_or_broken_report_is_an_error(gate: ModuleType, tmp_path: Path) -> None:
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text("", encoding="utf-8")
    assert gate.main(["--report", str(tmp_path / "absent.json"), "--exceptions", str(exceptions)]) == 2
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert gate.main(["--report", str(broken), "--exceptions", str(exceptions)]) == 2


@pytest.mark.req("NFR-26")
def test_cli_exit_codes(gate: ModuleType, tmp_path: Path) -> None:
    report = tmp_path / "audit.json"
    report.write_text(json.dumps(_report(_dep("examplepkg", "1.0.0", _vuln("CVE-2099-0001")))), encoding="utf-8")
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text(
        '[[exception]]\nid = "CVE-2099-0001"\npackage = "examplepkg"\nversions = ["1.0.0"]\n'
        'expires = "2099-02-01"\nreason = "synthetic"\nmitigation = "synthetic"\n',
        encoding="utf-8",
    )
    args = ["--report", str(report), "--exceptions", str(exceptions)]
    assert gate.main([*args, "--today", "2099-01-01"]) == 0
    assert gate.main([*args, "--today", "2099-03-01"]) == 1


@pytest.mark.req("NFR-26")
def test_repository_exceptions_are_valid_and_time_limited(gate: ModuleType) -> None:
    data = tomllib.loads(EXCEPTIONS.read_text(encoding="utf-8"))
    entries = data.get("exception", [])
    gate.validate_entries(entries)
    for entry in entries:
        assert date.fromisoformat(entry["expires"]) <= date(2027, 2, 28), "exceptions are short-lived"
        assert "repository owner" in entry["reason"]


# The accepted pillow advisory (GHSA-rr9w-vmjp-9cg9) is reachable only through PIL.ImageMath. The
# product must never use that module, so no product source may import or reference it.
_PRODUCT_ROOTS = ("packages", "apps", "workers", "adapters", "mcp")


def _product_sources() -> list[Path]:
    files: list[Path] = []
    for root in _PRODUCT_ROOTS:
        for path in (REPO_ROOT / root).rglob("*.py"):
            parts = path.relative_to(REPO_ROOT).parts
            if "src" in parts and not any(p in {"tests", "node_modules", ".venv"} for p in parts):
                files.append(path)
    return files


@pytest.mark.req("NFR-26")
def test_product_never_uses_pillow_imagemath() -> None:
    sources = _product_sources()
    assert sources, "no product sources found"
    offenders: list[str] = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = {a.name for a in node.names}
                if node.module == "PIL.ImageMath" or (node.module == "PIL" and "ImageMath" in names):
                    offenders.append(f"{path}:{node.lineno}")
            elif isinstance(node, ast.Import):
                if any(a.name == "PIL.ImageMath" for a in node.names):
                    offenders.append(f"{path}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr == "ImageMath":
                offenders.append(f"{path}:{node.lineno}")
            elif isinstance(node, ast.Constant) and node.value in ("PIL.ImageMath", "ImageMath"):
                offenders.append(f"{path}:{node.lineno}")
    assert offenders == [], f"PIL.ImageMath is used by product code: {offenders}"
