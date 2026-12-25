# SPDX-License-Identifier: Apache-2.0
"""Scan the BugClone container images for vulnerable OS and language packages (NFR-26).

Usage::

    uv run python scripts/dev/image_scan.py [--tag dev] [--only NAME ...] [--third-party]
                                            [--out build/image-scan] [--cache build/trivy-cache]
                                            [--dry-run] [--from-reports] [--json] [--root PATH]
                                            [--ignorefile security/trivyignore.yaml | --no-ignorefile]

The lockfile audit (``security.yml``, ``scripts/spec/cve_scan.py``) does not see the Debian and
Alpine packages of the container base images. This script closes that gap. It scans every product
image built by ``scripts/dev/build_images.py`` (``bugclone/<name>:<tag>``) with a pinned Trivy
image and writes, per image, the Trivy JSON report (``<name>.trivy.json``) and a SARIF report
(``<name>.sarif``), plus a merged ``image-scan-summary.json``.

How it runs:

* each image is exported with ``docker save`` and Trivy reads the archive in a throwaway
  ``bctest-trivy-*`` container; the Docker socket is never mounted into the scanner;
* the vulnerability database is downloaded once into ``--cache``; product scans then run with
  ``--network none``, ``--skip-db-update`` and ``--offline-scan``;
* ``--third-party`` also scans the pinned third-party images that the Compose files reference
  (PostgreSQL, Temporal, Caddy, Prometheus, Grafana, OpenTelemetry Collector) straight from their
  registry. Their findings are reported but do not fail the gate: the project can only bump the pin;
* ``--from-reports`` skips Docker and recomputes the summary and the gate from the
  ``*.trivy.json`` reports already in ``--out``.

Gate (Master NFR-26: no unmitigated critical vulnerability in shipped dependencies; high severity
addressed or covered by a documented risk approval): exit 1 when any product image has a CRITICAL
finding, fixed or not. HIGH findings are counted and listed for triage but do not fail the gate;
accepting one as a risk is a maintainer decision.

Accepted findings: product scans pass ``--ignorefile`` with ``security/trivyignore.yaml`` (a Trivy YAML
ignore file, mounted read-only). Every entry must name exact package versions (``purls`` with
``@version``), carry a ``statement`` with the reason and mitigation and an ``expired_at`` date at most
``IGNORE_MAX_DAYS`` ahead; an incomplete file fails the scan. Trivy stops applying an entry after its
expiry and when the installed package version changes, so the finding fails the gate again. The
summary lists the accepted entries; expired entries are warnings. Third-party scans never use it.
Exit 2 (``BLOCKED``) when Docker is missing, a
stack image was not built or the scanner failed. Nothing is pushed or published.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import devlib
import yaml
from build_images import IMAGES, ImageSpec

#: Trivy scanner image, pinned by version and multi-arch index digest (never ``latest``).
TRIVY_IMAGE = "aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
THIRD_PARTY_PREFIX = "third-party--"
REPORT_SUFFIX = ".trivy.json"
SUMMARY_NAME = "image-scan-summary.json"
COMPOSE_GLOB = "infrastructure/compose/compose.*.yaml"
#: Product images: local builds and the published copies that compose.release.yaml pins (scanned from the build).
PRODUCT_PREFIXES = ("bugclone/", "ghcr.io/elmarnazarov/bugclone/")
SCAN_TIMEOUT = 1800.0
IGNORE_FILE = "security/trivyignore.yaml"
IGNORE_MAX_DAYS = 45
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class _ComposeLoader(yaml.SafeLoader):
    """Safe loader that tolerates Compose merge tags such as ``!reset`` and ``!override``."""


def _construct_tagged(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> object:
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeLoader.add_multi_constructor("!", _construct_tagged)


@dataclass
class ScanReport:
    tag: str
    images: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    scanner: dict[str, Any] = field(default_factory=dict)
    accepted: list[dict[str, Any]] = field(default_factory=list)

    def totals(self, kind: str) -> dict[str, int]:
        result = dict.fromkeys(SEVERITIES, 0)
        for image in self.images:
            if image["kind"] == kind:
                for severity in SEVERITIES:
                    result[severity] += image["counts"][severity]
        return result

    @property
    def status(self) -> str:
        if self.totals("product")["CRITICAL"] > 0:
            return "fail"
        if self.blocked or not self.images:
            return "blocked"
        return "pass"

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "tag": self.tag,
            "gate": "fail on any CRITICAL finding in a product image (NFR-26)",
            "scanner": self.scanner,
            "totals": self.totals("product"),
            "third_party_totals": self.totals("third-party"),
            "images": self.images,
            "accepted": self.accepted,
            "warnings": self.warnings,
            "blocked": self.blocked,
            "notes": self.notes,
        }


class IgnoreFileError(ValueError):
    """The Trivy ignore file is incomplete or not time-limited."""


def load_ignore_file(path: Path, today: date) -> tuple[list[dict[str, Any]], list[str]]:
    """Validated accepted entries of a Trivy YAML ignore file and warnings for expired ones."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise IgnoreFileError(f"ignore file {path}: cannot read it ({exc})") from exc
    entries = data.get("vulnerabilities") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise IgnoreFileError(f"ignore file {path}: no 'vulnerabilities' entries")
    accepted: list[dict[str, Any]] = []
    warnings: list[str] = []
    for entry in entries:
        vid = str((entry or {}).get("id", "")).strip() if isinstance(entry, dict) else ""
        if not vid:
            raise IgnoreFileError(f"ignore file {path}: an entry has no id")
        purls = entry.get("purls")
        if not isinstance(purls, list) or not purls or not all(isinstance(p, str) and "@" in p for p in purls):
            raise IgnoreFileError(f"ignore file {path}: {vid} must list purls with exact versions")
        if not str(entry.get("statement") or "").strip():
            raise IgnoreFileError(f"ignore file {path}: {vid} has no statement (reason and mitigation)")
        raw = entry.get("expired_at")
        try:
            expires = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        except ValueError as exc:
            raise IgnoreFileError(f"ignore file {path}: {vid} needs an expired_at date") from exc
        if (expires - today).days > IGNORE_MAX_DAYS:
            raise IgnoreFileError(f"ignore file {path}: {vid} expires more than {IGNORE_MAX_DAYS} days ahead")
        if expires < today:
            warnings.append(f"accepted finding {vid} expired on {expires.isoformat()}; Trivy reports it again")
        accepted.append({"id": vid, "purls": list(purls), "expired_at": expires.isoformat()})
    return accepted, warnings


def third_party_refs(root: Path) -> list[str]:
    """Pinned third-party images referenced by the Compose files (product images excluded)."""
    refs: set[str] = set()
    for path in sorted(root.glob(COMPOSE_GLOB)):
        text = path.read_text(encoding="utf-8")
        data = yaml.load(text, Loader=_ComposeLoader) or {}  # noqa: S506 - SafeLoader subclass
        for service in (data.get("services") or {}).values():
            ref = (service or {}).get("image") if isinstance(service, dict) else None
            if isinstance(ref, str) and "${" not in ref and not ref.startswith(PRODUCT_PREFIXES):
                refs.add(ref)
    return sorted(refs)


def third_party_name(ref: str) -> str:
    return THIRD_PARTY_PREFIX + _UNSAFE_RE.sub("-", ref).strip("-")


def _finding(vuln: dict[str, Any]) -> dict[str, str]:
    return {
        "id": str(vuln.get("VulnerabilityID", "")),
        "package": str(vuln.get("PkgName", "")),
        "installed": str(vuln.get("InstalledVersion", "")),
        "fixed": str(vuln.get("FixedVersion", "")),
        "status": str(vuln.get("Status", "")),
    }


def summarize_report(name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Counts and the CRITICAL/HIGH findings of one Trivy JSON report."""
    counts = dict.fromkeys(SEVERITIES, 0)
    critical: list[dict[str, str]] = []
    high: list[dict[str, str]] = []
    for result in data.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            severity = str(vuln.get("Severity", "UNKNOWN")).upper()
            severity = severity if severity in counts else "UNKNOWN"
            counts[severity] += 1
            if severity == "CRITICAL":
                critical.append(_finding(vuln))
            elif severity == "HIGH":
                high.append(_finding(vuln))
    os_info = (data.get("Metadata") or {}).get("OS") or {}
    return {
        "name": name,
        "kind": "third-party" if name.startswith(THIRD_PARTY_PREFIX) else "product",
        "artifact": data.get("ArtifactName", ""),
        "os": " ".join(str(os_info[k]) for k in ("Family", "Name") if os_info.get(k)),
        "counts": counts,
        "critical": sorted(critical, key=lambda f: (f["id"], f["package"])),
        "high": sorted(high, key=lambda f: (f["id"], f["package"])),
    }


def collect_reports(out: Path, report: ScanReport) -> None:
    for path in sorted(out.glob("*" + REPORT_SUFFIX)):
        name = path.name[: -len(REPORT_SUFFIX)]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            report.blocked.append(f"{name}: unreadable Trivy report ({type(exc).__name__})")
            continue
        image = summarize_report(name, data)
        report.images.append(image)
        if image["kind"] == "third-party" and image["counts"]["CRITICAL"]:
            report.warnings.append(
                f"{name}: {image['counts']['CRITICAL']} CRITICAL finding(s) in a third-party image "
                "(report-only; bump the pin or record a maintainer risk decision)"
            )
    if not report.images and not report.blocked:
        report.blocked.append(f"no {REPORT_SUFFIX} reports in {out}")


class Scanner:
    """Runs Trivy in throwaway ``bctest-trivy-*`` containers (argv lists, no shell)."""

    def __init__(
        self, docker: str, root: Path, out: Path, cache: Path, *, dry_run: bool, ignorefile: Path | None = None
    ) -> None:
        self.docker = docker
        self.ignorefile = ignorefile
        self.root = root
        self.out = out
        self.cache = cache
        self.dry_run = dry_run

    def _run(self, argv: list[str], timeout: float = SCAN_TIMEOUT) -> int:
        if self.dry_run:
            print("DRY-RUN $ " + " ".join(argv))
            return 0
        return devlib.run(argv, cwd=self.root, timeout=timeout)

    def trivy(self, label: str, args: list[str], *, network: bool, policy: bool = False) -> int:
        name = f"bctest-trivy-{_UNSAFE_RE.sub('-', label)[:40]}-{uuid.uuid4().hex[:8]}"
        argv = [self.docker, "run", "--rm", "--name", name]
        if not network:
            argv += ["--network", "none"]
        getuid = getattr(os, "getuid", None)
        getgid = getattr(os, "getgid", None)
        if getuid is not None and getgid is not None:
            argv += ["--user", f"{getuid()}:{getgid()}"]
        argv += [
            "--env",
            "HOME=/tmp",
            "--mount",
            f"type=bind,source={self.out},target=/work",
            "--mount",
            f"type=bind,source={self.cache},target=/cache",
        ]
        if policy and self.ignorefile is not None:
            argv += ["--mount", f"type=bind,source={self.ignorefile.parent},target=/policy,readonly"]
            args = [*args, "--ignorefile", f"/policy/{self.ignorefile.name}"]
        argv += [TRIVY_IMAGE, *args]
        try:
            return self._run(argv)
        finally:
            if not self.dry_run:
                devlib.capture_quiet([self.docker, "rm", "--force", name], cwd=self.root)

    def image_exists(self, ref: str) -> bool:
        if self.dry_run:
            return True
        try:
            devlib.capture([self.docker, "image", "inspect", "--format", "{{.Id}}", ref], cwd=self.root)
        except RuntimeError:
            return False
        return True

    def version(self) -> dict[str, Any]:
        if self.dry_run:
            return {}
        try:
            text = devlib.capture(
                [
                    self.docker,
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--name",
                    f"bctest-trivy-version-{uuid.uuid4().hex[:8]}",
                    "--mount",
                    f"type=bind,source={self.cache},target=/cache",
                    TRIVY_IMAGE,
                    "version",
                    "--cache-dir",
                    "/cache",
                    "--format",
                    "json",
                ],
                cwd=self.root,
            )
            data: dict[str, Any] = json.loads(text)
        except (RuntimeError, json.JSONDecodeError):
            return {}
        db = data.get("VulnerabilityDB") or {}
        return {
            "version": data.get("Version", ""),
            "db_version": db.get("Version"),
            "db_updated_at": db.get("UpdatedAt"),
        }


def _scan_product(scanner: Scanner, spec: ImageSpec, tag: str, report: ScanReport) -> None:
    ref = f"{spec.repository}:{tag}"
    if not scanner.image_exists(ref):
        message = f"{spec.name}: image {ref} not found; run scripts/dev/build_images.py --tag {tag}"
        (report.notes if spec.optional else report.blocked).append(message)
        return
    archive = scanner.out / "archives" / f"{spec.name}.tar"
    archive.parent.mkdir(parents=True, exist_ok=True)
    try:
        if scanner._run([scanner.docker, "save", "--output", str(archive), ref]) != 0:
            report.blocked.append(f"{spec.name}: docker save failed")
            return
        common = ["--cache-dir", "/cache", "--quiet"]
        code = scanner.trivy(
            spec.name,
            [
                "image",
                *common,
                "--skip-db-update",
                "--offline-scan",
                "--scanners",
                "vuln",
                "--input",
                f"/work/archives/{spec.name}.tar",
                "--format",
                "json",
                "--output",
                f"/work/{spec.name}{REPORT_SUFFIX}",
            ],
            network=False,
            policy=True,
        )
        if code != 0:
            report.blocked.append(f"{spec.name}: trivy exited with {code}")
            return
        _sarif(scanner, spec.name, report)
    finally:
        if archive.exists() and not scanner.dry_run:
            archive.unlink()


def _scan_third_party(scanner: Scanner, ref: str, report: ScanReport) -> None:
    name = third_party_name(ref)
    code = scanner.trivy(
        name,
        [
            "image",
            "--cache-dir",
            "/cache",
            "--quiet",
            "--skip-db-update",
            "--scanners",
            "vuln",
            "--image-src",
            "remote",
            "--format",
            "json",
            "--output",
            f"/work/{name}{REPORT_SUFFIX}",
            ref,
        ],
        network=True,
    )
    if code != 0:
        report.blocked.append(f"{name}: trivy exited with {code}")
        return
    _sarif(scanner, name, report)


def _sarif(scanner: Scanner, name: str, report: ScanReport) -> None:
    code = scanner.trivy(
        f"{name}-sarif",
        ["convert", "--format", "sarif", "--output", f"/work/{name}.sarif", f"/work/{name}{REPORT_SUFFIX}"],
        network=False,
    )
    if code != 0:
        report.warnings.append(f"{name}: SARIF conversion failed (exit {code}); the JSON report is kept")


def scan(args: argparse.Namespace, root: Path, out: Path, report: ScanReport) -> int | None:
    docker = devlib.find_tool("docker")
    if docker is None and not args.dry_run:
        report.blocked.append("docker CLI not found; install Docker Desktop or Docker Engine")
        return devlib.EXIT_BLOCKED
    cache: Path = (args.cache or root / "build" / "trivy-cache").resolve()
    for directory in (out, cache):
        directory.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("*" + REPORT_SUFFIX):
        stale.unlink()
    scanner = Scanner(docker or "docker", root, out, cache, dry_run=args.dry_run, ignorefile=args.ignore_path)
    if scanner.trivy("db", ["image", "--cache-dir", "/cache", "--quiet", "--download-db-only"], network=True) != 0:
        report.blocked.append("trivy vulnerability database download failed")
        return devlib.EXIT_BLOCKED
    report.scanner = {"image": TRIVY_IMAGE, **scanner.version()}
    for spec in IMAGES:
        if not args.only or spec.name in args.only:
            _scan_product(scanner, spec, args.tag, report)
    if args.third_party:
        for ref in third_party_refs(root):
            _scan_third_party(scanner, ref, report)
    archives = out / "archives"
    if archives.is_dir() and not any(archives.iterdir()):
        archives.rmdir()
    return devlib.EXIT_OK if args.dry_run else None


def render(data: dict[str, Any]) -> str:
    lines = [f"image scan: {data['status'].upper()} (tag {data['tag']})"]
    for image in data["images"]:
        counts = ", ".join(f"{s} {image['counts'][s]}" for s in SEVERITIES)
        lines.append(f"  {image['name']} [{image['kind']}] {image['os']}: {counts}")
        for finding in image["critical"]:
            lines.append(
                f"    CRITICAL {finding['id']} {finding['package']} {finding['installed']} -> {finding['fixed'] or '-'}"
            )
    lines += [f"ACCEPTED: {a['id']} until {a['expired_at']}" for a in data.get("accepted", [])]
    lines += [f"WARN: {w}" for w in data["warnings"]]
    lines += [f"NOTE: {n}" for n in data["notes"]]
    lines += [f"BLOCKED: {b}" for b in data["blocked"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description="Scan BugClone container images with Trivy (NFR-26).")
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--tag", default="dev", help="tag of the built product images (default: dev)")
    parser.add_argument("--only", action="append", choices=[i.name for i in IMAGES], help="scan only these images")
    parser.add_argument("--third-party", action="store_true", help="also scan third-party images pinned in compose")
    parser.add_argument("--out", type=Path, help="report directory (default: build/image-scan)")
    parser.add_argument("--cache", type=Path, help="Trivy cache directory (default: build/trivy-cache)")
    parser.add_argument("--dry-run", action="store_true", help="print the docker commands without running them")
    parser.add_argument("--from-reports", action="store_true", help="summarize existing reports in --out only")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    parser.add_argument("--ignorefile", type=Path, help=f"Trivy YAML ignore file (default: {IGNORE_FILE})")
    parser.add_argument("--no-ignorefile", action="store_true", help="apply no ignore file (full findings)")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    args.ignore_path = None
    accepted: list[dict[str, Any]] = []
    ignore_warnings: list[str] = []
    if not args.no_ignorefile:
        candidate: Path = (args.ignorefile or root / IGNORE_FILE).resolve()
        if args.ignorefile is not None or candidate.is_file():
            try:
                accepted, ignore_warnings = load_ignore_file(candidate, datetime.now(UTC).date())
            except IgnoreFileError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return devlib.EXIT_FAILED
            args.ignore_path = candidate
    out: Path = (args.out or root / "build" / "image-scan").resolve()
    if args.tag == "latest" or not _TAG_RE.match(args.tag):
        print("ERROR: --tag must be a valid, explicit tag other than 'latest'", file=sys.stderr)
        return devlib.EXIT_FAILED
    report = ScanReport(tag=args.tag, accepted=accepted, warnings=list(ignore_warnings))
    if not args.from_reports:
        early = scan(args, root, out, report)
        if early is not None:
            if early == devlib.EXIT_BLOCKED:
                print("BLOCKED: " + "; ".join(report.blocked), file=sys.stderr)
            return early
    else:
        out.mkdir(parents=True, exist_ok=True)
    collect_reports(out, report)
    data = report.to_json()
    (out / SUMMARY_NAME).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(data, indent=2, sort_keys=True) if args.json else render(data))
    return {"pass": devlib.EXIT_OK, "fail": devlib.EXIT_FAILED}.get(data["status"], devlib.EXIT_BLOCKED)


if __name__ == "__main__":
    raise SystemExit(main())
