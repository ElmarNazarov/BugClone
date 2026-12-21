# SPDX-License-Identifier: Apache-2.0
"""Dependency vulnerability scan of the three lockfiles (Master NFR-26).

Usage::

    uv run python scripts/spec/cve_scan.py [--root PATH] [--out DIR] [--only python,js,rust]
        [--markdown FILE] [--rust-image rust:1.92-slim-trixie] [--pip-audit-version 2.10.1]
        [--cargo-audit-version 0.23.0]

Scanners (each one's raw output is kept in ``--out``):

* **Python** — ``uv export --frozen`` of every workspace package, extra and group (workspace members
  excluded), environment markers stripped so platform-specific pins are scanned too, then
  ``pip-audit --no-deps --disable-pip --vulnerability-service osv`` in an isolated
  ``uv run --with pip-audit==<version>`` environment;
* **JavaScript** — ``pnpm audit --json`` (npm registry bulk advisories) on ``pnpm-lock.yaml``;
* **Rust** — ``cargo audit --json`` (RustSec advisory database) on ``packages/engine-rs/Cargo.lock``,
  run in a throwaway ``bctest-cargo-audit-*`` container of the pinned Rust image (the lockfile is
  mounted read-only; ``cargo-audit`` is built inside it because Application Control blocks locally
  built binaries on the reference Windows host).

Severities: the GitHub advisory rating (``LOW``/``MODERATE``/``HIGH``/``CRITICAL``) of the advisory
or of its ``GHSA-*`` alias in OSV (``https://api.osv.dev``), else the CVSS 3.x base score computed
from the advisory's vector, else ``UNRATED``. Advisories reported under several ids (PYSEC, CVE,
GHSA, RUSTSEC) are counted once. Every advisory is tagged with the package's scope (``runtime`` or
``dev``) from ``license_audit.py``'s dependency closure.

Exit status: ``0`` when every requested scanner ran and no runtime CRITICAL/HIGH advisory is open;
``1`` when at least one is; ``3`` (BLOCKED) when a scanner or its advisory database could not be
reached — a blocked scan is never reported as clean.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import license_audit

RUST_IMAGE = "rust:1.92-slim-trixie"
PIP_AUDIT_VERSION = "2.10.1"
CARGO_AUDIT_VERSION = "0.23.0"
OSV = "https://api.osv.dev/v1/vulns/"
SEVERITIES = ("CRITICAL", "HIGH", "MODERATE", "LOW", "UNRATED")
USER_AGENT = "bugclone-cve-scan/1 (+local release tooling)"
EXIT_OK, EXIT_FINDINGS, EXIT_BLOCKED = 0, 1, 3


# ----------------------------------------------------------------------------- CVSS 3.x
_CVSS3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
    "I": {"H": 0.56, "L": 0.22, "N": 0.0},
    "A": {"H": 0.56, "L": 0.22, "N": 0.0},
}


def _roundup(value: float) -> float:
    scaled = round(value * 100_000)
    return scaled / 100_000.0 if scaled % 10_000 == 0 else (math.floor(scaled / 10_000) + 1) / 10.0


def cvss3_base_score(vector: str) -> float | None:
    """CVSS v3.0/3.1 base score of a vector string, ``None`` for other versions or malformed input."""
    if not vector.startswith(("CVSS:3.0/", "CVSS:3.1/")):
        return None
    try:
        metrics = dict(part.split(":", 1) for part in vector.split("/")[1:])
        scope_changed = metrics["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if scope_changed else 0.62, "H": 0.5 if scope_changed else 0.27}[metrics["PR"]]
        iss = 1 - (1 - _CVSS3["C"][metrics["C"]]) * (1 - _CVSS3["I"][metrics["I"]]) * (1 - _CVSS3["A"][metrics["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope_changed else 6.42 * iss
        exploitability = 8.22 * _CVSS3["AV"][metrics["AV"]] * _CVSS3["AC"][metrics["AC"]] * pr
        exploitability *= _CVSS3["UI"][metrics["UI"]]
    except (KeyError, ValueError):
        return None
    if impact <= 0:
        return 0.0
    total = 1.08 * (impact + exploitability) if scope_changed else impact + exploitability
    return _roundup(min(total, 10.0))


def severity_from_score(score: float) -> str:
    if score >= 9.0:
        return "CRITICAL"
    if score >= 7.0:
        return "HIGH"
    if score >= 4.0:
        return "MODERATE"
    return "LOW" if score > 0 else "UNRATED"


def normalize_rating(value: str) -> str:
    rating = value.strip().upper()
    return "MODERATE" if rating == "MEDIUM" else rating if rating in SEVERITIES else "UNRATED"


# ----------------------------------------------------------------------------- records
@dataclass
class Advisory:
    ecosystem: str
    package: str
    version: str
    id: str
    aliases: list[str] = field(default_factory=list)
    severity: str = "UNRATED"
    severity_source: str = ""
    fixed_in: list[str] = field(default_factory=list)
    scope: str = "dev"
    title: str = ""
    paths: list[str] = field(default_factory=list)


@dataclass
class ScanResult:
    ecosystem: str
    status: str = "BLOCKED"  # OK | BLOCKED
    tool: str = ""
    database: str = ""
    packages_scanned: int = 0
    raw_output: str = ""
    reason: str = ""
    advisories: list[Advisory] = field(default_factory=list)

    def counts(self) -> dict[str, dict[str, int]]:
        out = {s: {"runtime": 0, "dev": 0} for s in SEVERITIES}
        for adv in self.advisories:
            out[adv.severity][adv.scope] += 1
        return out


class OsvClient:
    """Read-only OSV lookups with a per-run cache; failures leave the advisory UNRATED."""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any] | None] = {}

    def get(self, vuln_id: str) -> dict[str, Any] | None:
        if vuln_id not in self._cache:
            if not re.fullmatch(r"[A-Za-z0-9._:-]+", vuln_id):
                self._cache[vuln_id] = None
                return None
            request = urllib.request.Request(OSV + vuln_id, headers={"User-Agent": USER_AGENT})  # noqa: S310
            try:
                with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - fixed https host
                    self._cache[vuln_id] = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
                self._cache[vuln_id] = None
        return self._cache[vuln_id]

    def rate(self, advisory: Advisory, vector: str | None = None) -> None:
        ghsa = [a for a in [advisory.id, *advisory.aliases] if a.startswith("GHSA-")]
        for candidate in ghsa:
            record = self.get(candidate)
            rating = ((record or {}).get("database_specific") or {}).get("severity")
            if isinstance(rating, str) and rating:
                advisory.severity, advisory.severity_source = normalize_rating(rating), f"GitHub rating ({candidate})"
                return
        vectors = [vector] if vector else []
        record = self.get(advisory.id)
        for entry in (record or {}).get("severity") or []:
            if isinstance(entry, dict) and isinstance(entry.get("score"), str):
                vectors.append(entry["score"])
        for candidate_vector in vectors:
            score = cvss3_base_score(candidate_vector)
            if score is not None:
                advisory.severity = severity_from_score(score)
                advisory.severity_source = f"CVSS {score} ({candidate_vector})"
                return
        advisory.severity, advisory.severity_source = "UNRATED", "no GitHub rating or CVSS 3 vector"


def dedupe(advisories: list[Advisory]) -> list[Advisory]:
    """One record per (package, version, advisory) even when reported under several aliases."""
    kept: list[Advisory] = []
    seen: dict[tuple[str, str], set[str]] = {}
    for adv in advisories:
        names = {adv.id, *adv.aliases}
        bucket = seen.setdefault((adv.package.lower(), adv.version), set())
        if names & bucket:
            bucket |= names
            continue
        bucket |= names
        kept.append(adv)
    return kept


def _run(argv: list[str], *, cwd: Path | None = None, timeout: float = 1800) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)


# ----------------------------------------------------------------------------- scanners
def scan_python(root: Path, out: Path, osv: OsvClient, version: str, scopes: dict[str, str]) -> ScanResult:
    result = ScanResult("pypi", tool=f"pip-audit {version} (OSV service)", database="OSV (api.osv.dev)")
    uv = shutil.which("uv")
    if uv is None:
        result.reason = "uv is not installed"
        return result
    exported = out / "python-requirements.txt"
    proc = _run(
        [uv, "export", "--frozen", "--all-packages", "--all-extras", "--all-groups", "--no-emit-workspace",
         "--no-hashes", "--format", "requirements-txt", "-o", str(exported)],
        cwd=root,
    )  # fmt: skip
    if proc.returncode != 0:
        result.reason = f"uv export failed (exit {proc.returncode})"
        return result
    pins = sorted(
        {re.split(r"\s*;", line, maxsplit=1)[0].strip() for line in exported.read_text(encoding="utf-8").splitlines()
         if re.match(r"^[A-Za-z0-9]", line)}
    )  # fmt: skip
    # Not named ``*requirements*.txt``: GitHub's dependency graph would parse the archived evidence
    # snapshot as a live manifest and raise Dependabot alerts for superseded pins.
    requirements = out / "python-pins-nomarkers.txt"
    requirements.write_text("\n".join(pins) + "\n", encoding="utf-8", newline="\n")
    exported.unlink()
    raw = out / "pip-audit.json"
    proc = _run(
        [uv, "run", "--no-project", "--isolated", "--with", f"pip-audit=={version}", "python", "-m", "pip_audit",
         "-r", str(requirements), "--no-deps", "--disable-pip", "--vulnerability-service", "osv", "-f", "json",
         "-o", str(raw), "--progress-spinner", "off"],
        cwd=out,
    )  # fmt: skip
    if not raw.is_file():
        result.reason = f"pip-audit produced no report (exit {proc.returncode}); OSV or PyPI unreachable?"
        return result
    data = json.loads(raw.read_text(encoding="utf-8"))
    # pip-audit writes platform line endings; keep the evidence file byte-stable across hosts.
    raw.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    deps = data.get("dependencies", [])
    skipped = [d["name"] for d in deps if d.get("skip_reason")]
    if skipped:
        result.reason = f"pip-audit skipped {len(skipped)} package(s): {', '.join(skipped[:10])}"
    result.packages_scanned = len(deps) - len(skipped)
    for dep in deps:
        for vuln in dep.get("vulns", []):
            result.advisories.append(
                Advisory(
                    "pypi",
                    dep["name"],
                    dep["version"],
                    vuln["id"],
                    aliases=list(vuln.get("aliases", [])),
                    fixed_in=list(vuln.get("fix_versions", [])),
                    scope=scopes.get(f"pypi:{license_audit._norm_py(dep['name'])}@{dep['version']}", "dev"),
                    title=(vuln.get("description") or "")[:160].replace("\n", " "),
                )
            )
    result.advisories = dedupe(result.advisories)
    for adv in result.advisories:
        osv.rate(adv)
    result.status = "OK" if not skipped else "BLOCKED"
    result.raw_output = raw.name
    return result


def scan_js(root: Path, out: Path, osv: OsvClient, scopes: dict[str, str]) -> ScanResult:
    result = ScanResult("npm", tool="pnpm audit", database="npm registry bulk advisories")
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        result.reason = "pnpm is not installed"
        return result
    version = _run([pnpm, "--version"], cwd=root).stdout.strip()
    result.tool = f"pnpm {version} audit"
    proc = _run([pnpm, "audit", "--json"], cwd=root, timeout=600)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        result.reason = f"pnpm audit printed no JSON (exit {proc.returncode}); registry unreachable?"
        return result
    if "error" in data or "advisories" not in data:
        result.reason = f"pnpm audit error: {str(data.get('error', data))[:200]}"
        return result
    raw = out / "pnpm-audit.json"
    raw.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    result.raw_output = raw.name
    result.packages_scanned = int((data.get("metadata") or {}).get("totalDependencies") or 0)
    for advisory in data["advisories"].values():
        versions = sorted({f["version"] for f in advisory.get("findings", [])})
        paths = sorted({p for f in advisory.get("findings", []) for p in f.get("paths", [])})
        for version_found in versions:
            scope = scopes.get(f"npm:{advisory['module_name']}@{version_found}", "dev")
            adv = Advisory(
                "npm",
                advisory["module_name"],
                version_found,
                advisory.get("github_advisory_id") or str(advisory.get("id")),
                aliases=list(advisory.get("cves") or []),
                severity=normalize_rating(str(advisory.get("severity", ""))),
                severity_source="npm advisory severity",
                fixed_in=[str(advisory.get("patched_versions", ""))],
                scope=scope,
                title=str(advisory.get("title", ""))[:160],
                paths=paths[:5],
            )
            result.advisories.append(adv)
    result.status = "OK"
    return result


def scan_rust(root: Path, out: Path, osv: OsvClient, image: str, version: str, scopes: dict[str, str]) -> ScanResult:
    result = ScanResult("cargo", tool=f"cargo-audit {version} in {image}", database="RustSec advisory-db")
    docker = shutil.which("docker")
    if docker is None or _run([docker, "info"], timeout=60).returncode != 0:
        result.reason = "Docker is not available for the cargo-audit container"
        return result
    lock = root / "packages" / "engine-rs" / "Cargo.lock"
    name = f"bctest-cargo-audit-{secrets.token_hex(4)}"
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        result.reason = f"invalid cargo-audit version {version!r}"
        return result
    script = (  # runs inside the throwaway container; the version is validated above
        f"cargo install cargo-audit --locked --version {version} --root /opt/ca --quiet >/opt/install.log 2>&1 "
        "|| { tail -20 /opt/install.log >&2; exit 90; }; "
        "/opt/ca/bin/cargo-audit --version >&2; "
        "/opt/ca/bin/cargo-audit audit --json --file /scan/Cargo.lock"
    )
    proc = _run(
        [docker, "run", "--rm", "--name", name, "--label", "org.bugclone.test=cve-scan", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges:true", "-v", f"{lock}:/scan/Cargo.lock:ro", image, "sh", "-c", script],
        timeout=3600,
    )  # fmt: skip
    _run([docker, "rm", "-f", name], timeout=60)
    if proc.returncode == 90:
        result.reason = "cargo-audit could not be built in the container (crates.io unreachable?)"
        return result
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        errors = [line.strip() for line in proc.stderr.splitlines() if line.strip().startswith("error")]
        detail = f": {errors[-1][:200]}" if errors else "; advisory database unreachable?"
        result.reason = f"cargo audit printed no JSON (exit {proc.returncode}){detail}"
        return result
    raw = out / "cargo-audit.json"
    raw.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    result.raw_output = raw.name
    database = data.get("database") or {}
    result.database = (
        f"RustSec advisory-db ({database.get('advisory-count', '?')} advisories, "
        f"last commit {str(database.get('last-commit', '?'))[:12]}, updated {database.get('last-updated', '?')})"
    )
    result.tool = f"{proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else 'cargo-audit'} in {image}"
    lockfile = data.get("lockfile") or {}
    result.packages_scanned = int(lockfile.get("dependency-count") or 0)
    for item in (data.get("vulnerabilities") or {}).get("list", []):
        advisory = item.get("advisory") or {}
        package = item.get("package") or {}
        adv = Advisory(
            "cargo",
            str(package.get("name")),
            str(package.get("version")),
            str(advisory.get("id")),
            aliases=list(advisory.get("aliases") or []),
            fixed_in=list((item.get("versions") or {}).get("patched") or []),
            scope=scopes.get(f"cargo:{package.get('name')}@{package.get('version')}", "dev"),
            title=str(advisory.get("title", ""))[:160],
        )
        osv.rate(adv, advisory.get("cvss"))
        result.advisories.append(adv)
    warnings = data.get("warnings") or {}
    for kind, items in warnings.items():
        for item in items or []:
            advisory = item.get("advisory") or {}
            package = item.get("package") or {}
            result.advisories.append(
                Advisory(
                    "cargo",
                    str(package.get("name")),
                    str(package.get("version")),
                    str(advisory.get("id") or kind),
                    severity="UNRATED",
                    severity_source=f"cargo-audit warning: {kind}",
                    scope=scopes.get(f"cargo:{package.get('name')}@{package.get('version')}", "dev"),
                    title=str(advisory.get("title", kind))[:160],
                )
            )
    result.status = "OK"
    return result


# ----------------------------------------------------------------------------- report
def scope_index(root: Path) -> dict[str, str]:
    """``eco:name@version`` -> runtime/dev from the licence audit's dependency closure."""
    index: dict[str, str] = {}
    for pkg in license_audit.uv_packages(root / "uv.lock"):
        index[f"pypi:{license_audit._norm_py(pkg.name)}@{pkg.version}"] = pkg.scope
    for pkg in license_audit.pnpm_packages(root / "pnpm-lock.yaml"):
        index[f"npm:{pkg.name}@{pkg.version}"] = pkg.scope
    for pkg in license_audit.cargo_packages(root / "packages/engine-rs/Cargo.lock", root / "packages/engine-rs"):
        index[f"cargo:{pkg.name}@{pkg.version}"] = pkg.scope
    return index


def exit_code(results: list[ScanResult]) -> int:
    if any(r.status != "OK" for r in results):
        return EXIT_BLOCKED
    open_high = [
        a for r in results for a in r.advisories if a.scope == "runtime" and a.severity in ("CRITICAL", "HIGH")
    ]
    return EXIT_FINDINGS if open_high else EXIT_OK


def render_markdown(results: list[ScanResult], started: str, code: int) -> str:
    lines = [
        "# Dependency vulnerability scan",
        "",
        f"Started {started} by `scripts/spec/cve_scan.py` (exit {code}).",
        "",
        "| Ecosystem | Status | Tool | Database | Scanned | CRITICAL | HIGH | MODERATE | LOW | UNRATED |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        counts = r.counts()
        cells = " | ".join(f"{counts[s]['runtime'] + counts[s]['dev']} ({counts[s]['runtime']} rt)" for s in SEVERITIES)
        lines.append(f"| {r.ecosystem} | {r.status} | {r.tool} | {r.database} | {r.packages_scanned} | {cells} |")
    for r in results:
        if r.reason:
            lines += ["", f"* {r.ecosystem}: {r.reason}"]
    lines += ["", "## Advisories", "", "| Package | Version | Scope | Advisory | Severity | Fixed in | Source |",
              "|---|---|---|---|---|---|---|"]  # fmt: skip
    for r in results:
        for a in sorted(r.advisories, key=lambda a: (SEVERITIES.index(a.severity), a.package, a.id)):
            lines.append(
                f"| {a.ecosystem}:{a.package} | {a.version} | {a.scope} | {a.id} | {a.severity} | "
                f"{', '.join(a.fixed_in) or '-'} | {a.severity_source} |"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dependency vulnerability scan of the lockfiles (NFR-26).")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, required=True, help="directory for the raw scanner outputs and summary")
    parser.add_argument("--only", default="python,js,rust")
    parser.add_argument("--markdown", type=Path, default=None)
    parser.add_argument("--rust-image", default=RUST_IMAGE)
    parser.add_argument("--pip-audit-version", default=PIP_AUDIT_VERSION)
    parser.add_argument("--cargo-audit-version", default=CARGO_AUDIT_VERSION)
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    out: Path = args.out.resolve()  # pip-audit runs with cwd=out, so relative paths would break
    out.mkdir(parents=True, exist_ok=True)
    wanted = {w.strip() for w in args.only.split(",") if w.strip()}
    unknown = wanted - {"python", "js", "rust"}
    if unknown:
        parser.error(f"unknown scanner(s): {', '.join(sorted(unknown))}")
    started = datetime.now(UTC).isoformat(timespec="seconds")
    scopes = scope_index(root)
    osv = OsvClient()
    results: list[ScanResult] = []
    if "python" in wanted:
        results.append(scan_python(root, out, osv, args.pip_audit_version, scopes))
    if "js" in wanted:
        results.append(scan_js(root, out, osv, scopes))
    if "rust" in wanted:
        results.append(scan_rust(root, out, osv, args.rust_image, args.cargo_audit_version, scopes))
    code = exit_code(results)
    summary = {
        "schema_version": "bugclone.cve-scan.v1",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "exit_code": code,
        "results": [{**asdict(r), "counts": r.counts()} for r in results],
    }
    (out / "cve-scan-summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    text = render_markdown(results, started, code)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8", newline="\n")
    for r in results:
        counts = {s: c["runtime"] + c["dev"] for s, c in r.counts().items()}
        print(f"{r.ecosystem}: {r.status} scanned={r.packages_scanned} {json.dumps(counts)} {r.reason}".rstrip())
    print(f"exit {code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
