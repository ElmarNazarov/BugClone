# SPDX-License-Identifier: Apache-2.0
"""Container image vulnerability scan contracts (NFR-26, TH-10).

NFR-26 asks for a release CVE scan with no unmitigated critical vulnerability in shipped
dependencies. The lockfile audit lives in ``security.yml``; it does not see the OS packages of the
container base images. ``image-scan.yml`` and ``scripts/dev/image_scan.py`` close that gap: they
build the product images, scan their OS and language packages with a pinned Trivy image, upload
JSON and SARIF reports and fail on any CRITICAL finding in a product image.

The scan script is also exercised offline: ``--from-reports`` recomputes the summary and the gate
from synthetic Trivy JSON reports, so no Docker engine or network is needed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SCAN_SCRIPT = "scripts/dev/image_scan.py"

LoadYaml = Callable[[Path], Any]
RunJson = Callable[..., tuple[int, dict[str, Any]]]

_PINNED_IMAGE_RE = re.compile(r"^[a-z0-9./-]+:v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps", []))


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


def _uses(job: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    return [step for step in _steps(job) if str(step.get("uses", "")).startswith(prefix)]


# ----------------------------------------------------------------------------- image-scan.yml


@pytest.mark.req("NFR-26", "TH-10")
def test_image_scan_workflow_builds_scans_and_uploads(load_yaml: LoadYaml) -> None:
    workflow = load_yaml(WORKFLOWS / "image-scan.yml")
    triggers = workflow.get(True, workflow.get("on"))
    assert {"pull_request", "push", "schedule", "workflow_dispatch"} <= set(triggers)
    assert "pull_request_target" not in triggers
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert set((job.get("permissions") or {"contents": "read"}).items()) <= {("contents", "read")}
    runs = _runs(job)
    assert "scripts/dev/build_images.py" in runs
    assert "scripts/dev/image_scan.py" in runs
    assert "--third-party" in runs, "third-party images referenced by compose are reported too"
    uploads = _uses(job, "actions/upload-artifact@")
    assert uploads, "the JSON and SARIF reports are uploaded as artifacts"
    assert all(step.get("if") == "always()" for step in uploads), "reports are uploaded even when the gate fails"
    assert any("build/image-scan" in str(step["with"]["path"]) for step in uploads)


@pytest.mark.req("NFR-26", "TH-10")
def test_image_scan_triggers_cover_image_inputs(load_yaml: LoadYaml) -> None:
    workflow = load_yaml(WORKFLOWS / "image-scan.yml")
    triggers = workflow.get(True, workflow.get("on"))
    for event in ("push", "pull_request"):
        paths = triggers[event]["paths"]
        for needed in ("infrastructure/docker/**", "infrastructure/runner-images/**", "uv.lock", "pnpm-lock.yaml"):
            assert needed in paths, f"{event} must trigger on {needed}"
    assert triggers["schedule"], "new advisories for unchanged images are caught by a scheduled scan"


# ----------------------------------------------------------------------------- image_scan.py


def _scan_module_text() -> str:
    return (REPO_ROOT / SCAN_SCRIPT).read_text(encoding="utf-8")


@pytest.mark.req("NFR-26", "TH-10")
def test_scan_script_pins_trivy_by_version_and_digest() -> None:
    match = re.search(r'^TRIVY_IMAGE\s*=\s*"([^"]+)"', _scan_module_text(), re.MULTILINE)
    assert match, "TRIVY_IMAGE constant"
    assert _PINNED_IMAGE_RE.match(match.group(1)), match.group(1)
    assert ":latest" not in match.group(1)


@pytest.mark.req("NFR-26")
def test_scan_script_dry_run_lists_bctest_containers_and_never_pushes(run_script: Callable[..., Any]) -> None:
    proc = run_script(SCAN_SCRIPT, "--dry-run", "--only", "api", "--tag", "dev")
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout
    assert "--name bctest-trivy-" in proc.stdout
    assert "bugclone/api:dev" in proc.stdout
    assert "docker.sock" not in proc.stdout, "the scanner reads an image archive, never the Docker socket"
    assert " push" not in proc.stdout


@pytest.mark.req("NFR-26")
def test_scan_script_third_party_scans_compose_pins_remotely(run_script: Callable[..., Any]) -> None:
    proc = run_script(SCAN_SCRIPT, "--dry-run", "--only", "api", "--third-party")
    assert proc.returncode == 0, proc.stderr
    remote = [line for line in proc.stdout.splitlines() if "--image-src remote" in line]
    assert any(re.search(r" postgres:16\.\d+-alpine@sha256:[0-9a-f]{64}$", line) for line in remote), proc.stdout
    assert any(" caddy:" in line for line in remote), "team overlay images (with !reset tags) are parsed"
    assert not any("bugclone/" in line for line in remote), "product images are scanned from the local build"


@pytest.mark.req("NFR-26")
def test_scan_script_blocked_without_docker(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    proc = run_script(SCAN_SCRIPT, "--out", str(tmp_path / "out"), env={"PATH": str(tmp_path)})
    assert proc.returncode == 2
    assert "BLOCKED" in proc.stderr


def _vuln(vid: str, severity: str, pkg: str = "libexample") -> dict[str, Any]:
    return {
        "VulnerabilityID": vid,
        "PkgName": pkg,
        "InstalledVersion": "1.0.0",
        "FixedVersion": "1.0.1",
        "Status": "fixed",
        "Severity": severity,
    }


def _write_report(directory: Path, name: str, vulns: list[dict[str, Any]]) -> None:
    report = {
        "SchemaVersion": 2,
        "ArtifactName": f"/work/archives/{name}.tar",
        "ArtifactType": "container_image",
        "Metadata": {"OS": {"Family": "debian", "Name": "13.2"}},
        "Results": [
            {"Target": "os-packages", "Class": "os-pkgs", "Type": "debian", "Vulnerabilities": vulns},
            {"Target": "lang", "Class": "lang-pkgs", "Type": "python-pkg"},
        ],
    }
    (directory / f"{name}.trivy.json").write_text(json.dumps(report), encoding="utf-8")


@pytest.mark.req("NFR-26")
def test_scan_summary_passes_without_critical(tmp_path: Path, run_json: RunJson) -> None:
    _write_report(tmp_path, "api", [_vuln("CVE-2099-0001", "HIGH"), _vuln("CVE-2099-0002", "LOW")])
    code, report = run_json(SCAN_SCRIPT, "--from-reports", "--out", str(tmp_path))
    assert code == 0, report
    assert report["status"] == "pass"
    (image,) = report["images"]
    assert image["name"] == "api"
    assert image["kind"] == "product"
    assert image["counts"]["HIGH"] == 1
    assert image["counts"]["CRITICAL"] == 0
    assert report["totals"]["HIGH"] == 1
    assert (tmp_path / "image-scan-summary.json").is_file()


@pytest.mark.req("NFR-26")
def test_scan_gate_fails_on_critical_in_product_image(tmp_path: Path, run_json: RunJson) -> None:
    _write_report(tmp_path, "worker", [_vuln("CVE-2099-0100", "CRITICAL", "libssl"), _vuln("CVE-2099-0101", "HIGH")])
    code, report = run_json(SCAN_SCRIPT, "--from-reports", "--out", str(tmp_path))
    assert code == 1
    assert report["status"] == "fail"
    (image,) = report["images"]
    assert image["critical"] == [
        {"id": "CVE-2099-0100", "package": "libssl", "installed": "1.0.0", "fixed": "1.0.1", "status": "fixed"}
    ]


@pytest.mark.req("NFR-26")
def test_scan_gate_reports_third_party_critical_without_failing(tmp_path: Path, run_json: RunJson) -> None:
    _write_report(tmp_path, "api", [])
    _write_report(tmp_path, "third-party--postgres-16.16-alpine", [_vuln("CVE-2099-0200", "CRITICAL")])
    code, report = run_json(SCAN_SCRIPT, "--from-reports", "--out", str(tmp_path))
    assert code == 0, report
    assert report["status"] == "pass"
    kinds = {image["name"]: image["kind"] for image in report["images"]}
    assert kinds == {"api": "product", "third-party--postgres-16.16-alpine": "third-party"}
    assert any("third-party" in warning and "CRITICAL" in warning for warning in report["warnings"])


@pytest.mark.req("NFR-26")
def test_scan_summary_blocked_without_reports(tmp_path: Path, run_json: RunJson) -> None:
    code, report = run_json(SCAN_SCRIPT, "--from-reports", "--out", str(tmp_path))
    assert code == 2
    assert report["status"] == "blocked"


IGNORE_FILE = REPO_ROOT / "security" / "trivyignore.yaml"
ACCEPTED_IDS = {"CVE-2026-115490", "CVE-2026-116375", "CVE-2026-6653"}


def _write_ignore(path: Path, entries: list[dict[str, Any]]) -> Path:
    path.write_text(yaml.safe_dump({"vulnerabilities": entries}), encoding="utf-8")
    return path


def _ignore_entry(**over: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "CVE-2099-0100",
        "purls": ["pkg:deb/debian/libssl@1.0.0?arch=amd64"],
        "statement": "synthetic acceptance; mitigation: synthetic",
        "expired_at": (date.today() + timedelta(days=10)).isoformat(),
    }
    entry.update(over)
    return entry


@pytest.mark.req("NFR-26")
def test_scan_applies_the_accepted_ignore_file_to_product_scans_only(run_script: Callable[..., Any]) -> None:
    proc = run_script(SCAN_SCRIPT, "--dry-run", "--only", "worker", "--third-party")
    assert proc.returncode == 0, proc.stderr
    product = [line for line in proc.stdout.splitlines() if "/work/archives/worker.tar" in line]
    assert product and all("--ignorefile /policy/trivyignore.yaml" in line for line in product), proc.stdout
    assert all("target=/policy,readonly" in line for line in product)
    remote = [line for line in proc.stdout.splitlines() if "--image-src remote" in line]
    assert remote and not any("--ignorefile" in line for line in remote)
    plain = run_script(SCAN_SCRIPT, "--dry-run", "--only", "worker", "--no-ignorefile")
    assert plain.returncode == 0, plain.stderr
    assert "--ignorefile" not in plain.stdout


@pytest.mark.req("NFR-26")
def test_accepted_ignore_entries_are_exact_and_time_limited() -> None:
    assert not (REPO_ROOT / ".trivyignore").exists(), "only the reviewed YAML file is applied"
    assert not (REPO_ROOT / "security" / "trivyignore.proposed.yaml").exists(), "the proposal became the file"
    entries = yaml.safe_load(IGNORE_FILE.read_text(encoding="utf-8"))["vulnerabilities"]
    assert {entry["id"] for entry in entries} == ACCEPTED_IDS, "exactly the three unfixed Debian CVEs"
    for entry in entries:
        assert entry["purls"] and all("@" in purl for purl in entry["purls"]), "exact package versions only"
        assert str(entry["expired_at"]) <= "2027-02-28", "acceptances are short-lived"
        assert "repository owner's instruction of 2026-12-23" in entry["statement"]
        assert "mitigation" in entry["statement"].lower()


@pytest.mark.req("NFR-26")
def test_scan_summary_lists_accepted_and_expired_entries(tmp_path: Path, run_json: RunJson) -> None:
    out = tmp_path / "out"
    out.mkdir()
    _write_report(out, "api", [])
    ignore = _write_ignore(
        tmp_path / "ignore.yaml",
        [_ignore_entry(), _ignore_entry(id="CVE-2099-0101", expired_at="2000-01-01")],
    )
    code, report = run_json(SCAN_SCRIPT, "--from-reports", "--out", str(out), "--ignorefile", str(ignore))
    assert code == 0, report
    assert [entry["id"] for entry in report["accepted"]] == ["CVE-2099-0100", "CVE-2099-0101"]
    assert any("CVE-2099-0101" in warning and "expired" in warning for warning in report["warnings"])


@pytest.mark.req("NFR-26")
def test_scan_refuses_an_incomplete_or_open_ended_ignore_file(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    out = tmp_path / "out"
    out.mkdir()
    _write_report(out, "api", [])
    broken = (
        _ignore_entry(expired_at=None),
        _ignore_entry(purls=[]),
        _ignore_entry(purls=["pkg:deb/debian/libssl"]),
        _ignore_entry(statement=""),
        _ignore_entry(expired_at="2999-01-01"),
    )
    for index, entry in enumerate(broken):
        entry = {k: v for k, v in entry.items() if v is not None}
        ignore = _write_ignore(tmp_path / f"ignore-{index}.yaml", [entry])
        proc = run_script(SCAN_SCRIPT, "--from-reports", "--out", str(out), "--ignorefile", str(ignore))
        assert proc.returncode == 1, (entry, proc.stdout, proc.stderr)
        assert "ignore file" in proc.stderr
