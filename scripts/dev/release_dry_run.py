# SPDX-License-Identifier: Apache-2.0
"""Release dry run: verify release preconditions without building or publishing anything.

Usage::

    uv run python scripts/dev/release_dry_run.py [--version X.Y.Z] [--final] [--skip-drift]
                                                 [--out build/release] [--json] [--root PATH]

Checks (Master §17, NFR-26, NFR-30):

1. **Version consistency** across the root ``pyproject.toml`` and ``package.json``, every uv
   workspace member, every pnpm workspace package, the Rust engine crates, ``bugclone_domain``'s
   ``TOOL_VERSION`` and the Helm chart (``version``/``appVersion``).
2. **CHANGELOG** has a ``## [X.Y.Z]`` entry. An entry marked *Unreleased* is a warning in a dry run
   and an error with ``--final``.
3. **Contract drift**: ``scripts/spec/check_contract_drift.py`` (schema export check and examples).
   **Contract freeze** (NFR-21): ``scripts/spec/check_contract_freeze.py`` against the v1 baseline. An
   unregistered breaking change is an error; additive changes the baseline does not include yet are a
   warning, and an error with ``--final`` (the release commit refreshes the baseline with ``--update``).
   **Contract set version**: from release 1.0.0 on, the major version of ``CONTRACTS_VERSION`` equals the
   major version of the release, and the baseline's ``versions.json`` records the same
   ``CONTRACTS_VERSION`` (a mismatch is a warning, an error with ``--final``). See
   ``docs/operations/release.md`` ("Version bumps of the release commit").
4. **Image pins**: container images referenced by Dockerfiles, compose files and Helm values carry an
   explicit tag other than ``latest``.
5. **Dependency inventory** for the SBOM: a CycloneDX 1.6 JSON inventory of every locked third-party
   package (``uv.lock``, ``pnpm-lock.yaml``, ``packages/engine-rs/Cargo.lock``) written to
   ``build/release/`` (git-ignored). Licence data is not part of lockfiles; the release workflow
   enriches the inventory with an SBOM generator and runs the licence review.

Nothing is published, pushed, tagged or signed by this script.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import devlib
import yaml

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_CHANGELOG_RE = re.compile(r"^##\s+\[([^\]]+)\](.*)$")
_CONTRACTS_VERSION_RE = re.compile(
    r"^CONTRACTS_VERSION(?:\s*:\s*[A-Za-z_\[\], ]+)?\s*=\s*['\"]([^'\"]+)['\"]", re.MULTILINE
)
_FREEZE_DIR = Path("specs") / "026-benchmark-final-release" / "contracts" / "v1"
_TOOL_VERSION_RE = re.compile(r"^TOOL_VERSION(?:\s*:\s*[A-Za-z_\[\], ]+)?\s*=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE | re.MULTILINE)
_ARG_IMAGE_RE = re.compile(r"^\s*ARG\s+([A-Z0-9_]*IMAGE)=(\S+)\s*$", re.MULTILINE)
_ENV_DEFAULT_RE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*:?-([^}]+)\}$")


@dataclass
class ReleaseReport:
    version: str = ""
    final: bool = False
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    versions: dict[str, str] = field(default_factory=dict)
    images: dict[str, list[str]] = field(default_factory=dict)
    inventory: dict[str, Any] = field(default_factory=dict)
    drift: dict[str, Any] = field(default_factory=dict)
    contracts: dict[str, Any] = field(default_factory=dict)
    freeze: dict[str, Any] = field(default_factory=dict)
    published: bool = False


# ----------------------------------------------------------------------------- versions


def _toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def uv_members(root: Path) -> list[Path]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    workspace = _toml(pyproject).get("tool", {}).get("uv", {}).get("workspace", {})
    excluded = {p.resolve() for pattern in workspace.get("exclude", []) for p in root.glob(pattern)}
    members: list[Path] = []
    for pattern in workspace.get("members", []):
        for candidate in sorted(root.glob(pattern)):
            if (candidate / "pyproject.toml").is_file() and candidate.resolve() not in excluded:
                members.append(candidate)
    return members


def pnpm_members(root: Path) -> list[Path]:
    config = root / "pnpm-workspace.yaml"
    if not config.is_file():
        return []
    data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    members: list[Path] = []
    for pattern in data.get("packages") or []:
        if isinstance(pattern, str) and not pattern.startswith("!"):
            members.extend(p for p in sorted(root.glob(pattern)) if (p / "package.json").is_file())
    return members


def collect_versions(root: Path, report: ReleaseReport) -> None:
    def record(label: str, value: object) -> None:
        if isinstance(value, str):
            report.versions[label] = value
        else:
            report.warnings.append(f"{label}: no static version string")

    if (root / "pyproject.toml").is_file():
        record("pyproject.toml", _toml(root / "pyproject.toml").get("project", {}).get("version"))
    if (root / "package.json").is_file():
        record("package.json", _json(root / "package.json").get("version"))
    for member in uv_members(root):
        rel = member.relative_to(root).as_posix()
        project = _toml(member / "pyproject.toml").get("project", {})
        if "version" in project.get("dynamic", []):
            report.warnings.append(f"{rel}/pyproject.toml: dynamic version not checked")
            continue
        record(f"{rel}/pyproject.toml", project.get("version"))
    for member in pnpm_members(root):
        rel = member.relative_to(root).as_posix()
        record(f"{rel}/package.json", _json(member / "package.json").get("version"))
    engine = root / "packages" / "engine-rs"
    for cargo in sorted(engine.rglob("Cargo.toml")) if engine.is_dir() else []:
        if "target" in cargo.relative_to(engine).parts:
            continue
        data = _toml(cargo)
        rel = cargo.relative_to(root).as_posix()
        ws_version = data.get("workspace", {}).get("package", {}).get("version")
        if isinstance(ws_version, str):
            report.versions[f"{rel} [workspace.package]"] = ws_version
        pkg_version = data.get("package", {}).get("version")
        if isinstance(pkg_version, str):
            report.versions[rel] = pkg_version
    version_py = root / "packages" / "domain" / "src" / "bugclone_domain" / "version.py"
    if version_py.is_file():
        match = _TOOL_VERSION_RE.search(version_py.read_text(encoding="utf-8"))
        if match:
            report.versions["bugclone_domain.TOOL_VERSION"] = match.group(1)
        else:
            report.warnings.append("bugclone_domain/version.py: TOOL_VERSION not found")
    chart = root / "infrastructure" / "helm" / "bugclone" / "Chart.yaml"
    if chart.is_file():
        data = yaml.safe_load(chart.read_text(encoding="utf-8")) or {}
        record("helm Chart.yaml version", str(data.get("version")) if data.get("version") is not None else None)
        record(
            "helm Chart.yaml appVersion", str(data.get("appVersion")) if data.get("appVersion") is not None else None
        )
    for label, value in sorted(report.versions.items()):
        if value != report.version:
            report.errors.append(f"version mismatch: {label} = {value!r}, expected {report.version!r}")


# ----------------------------------------------------------------------------- changelog


def check_changelog(root: Path, report: ReleaseReport) -> None:
    path = root / "CHANGELOG.md"
    if not path.is_file():
        report.errors.append("CHANGELOG.md missing")
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _CHANGELOG_RE.match(line)
        if match and match.group(1).strip() == report.version:
            if "unreleased" in match.group(2).lower():
                message = f"CHANGELOG.md: [{report.version}] is marked Unreleased"
                (report.errors if report.final else report.warnings).append(message)
            return
    report.errors.append(f"CHANGELOG.md has no '## [{report.version}]' entry")


# ----------------------------------------------------------------------------- contract drift


def check_drift(root: Path, report: ReleaseReport) -> None:
    script = root / "scripts" / "spec" / "check_contract_drift.py"
    if not script.is_file():
        report.errors.append("scripts/spec/check_contract_drift.py missing")
        return
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "--json", "--root", str(root)],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired:
        report.errors.append("contract drift check timed out")
        return
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError:
        tail = (completed.stderr or completed.stdout).strip().splitlines()[-3:]
        report.errors.append("contract drift check produced no JSON: " + " | ".join(tail))
        return
    report.drift = {"ok": completed.returncode == 0, "errors": data.get("errors", [])}
    for error in data.get("errors", []):
        report.errors.append(f"contract drift: {error}")
    if completed.returncode != 0 and not data.get("errors"):
        report.errors.append(f"contract drift check exited with {completed.returncode}")


def _final_or_warning(report: ReleaseReport, message: str) -> None:
    (report.errors if report.final else report.warnings).append(message)


def check_contract_set(root: Path, report: ReleaseReport) -> None:
    """The release commit's contract-set version (docs/operations/release.md, "Version bumps")."""
    version_py = root / "packages" / "domain" / "src" / "bugclone_domain" / "version.py"
    if not version_py.is_file():
        return
    match = _CONTRACTS_VERSION_RE.search(version_py.read_text(encoding="utf-8"))
    if not match:
        report.errors.append("bugclone_domain/version.py: CONTRACTS_VERSION not found")
        return
    contracts = match.group(1)
    report.contracts["CONTRACTS_VERSION"] = contracts
    release_major = int(report.version.split(".", 1)[0])
    contracts_major = contracts.split(".", 1)[0]
    if release_major >= 1 and contracts_major != str(release_major):
        report.errors.append(
            f"CONTRACTS_VERSION = {contracts!r}: from 1.0.0 on its major version must equal the release's "
            f"({release_major}); the release commit sets it (docs/operations/release.md)"
        )
    versions_json = root / _FREEZE_DIR / "versions.json"
    if not versions_json.is_file():
        _final_or_warning(report, f"{(_FREEZE_DIR / 'versions.json').as_posix()} missing: no contract baseline")
        return
    baseline = _json(versions_json).get("contracts_version")
    report.contracts["baseline"] = baseline
    if baseline != contracts:
        _final_or_warning(
            report,
            f"contract baseline records contracts_version {baseline!r}, CONTRACTS_VERSION is {contracts!r}: "
            "refresh it with check_contract_freeze.py --update",
        )


def check_freeze(root: Path, report: ReleaseReport) -> None:
    script = root / "scripts" / "spec" / "check_contract_freeze.py"
    if not script.is_file():
        report.errors.append("scripts/spec/check_contract_freeze.py missing")
        return
    try:
        completed = subprocess.run(
            [sys.executable, str(script), "--json", "--freeze-dir", str(root / _FREEZE_DIR)],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired:
        report.errors.append("contract freeze check timed out")
        return
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError:
        tail = (completed.stderr or completed.stdout).strip().splitlines()[-3:]
        report.errors.append("contract freeze check produced no JSON: " + " | ".join(tail))
        return
    counts = {name: len(items) for name, items in data.items() if isinstance(items, list)}
    report.freeze = {"ok": completed.returncode == 0, **counts}
    for item in data.get("breaking", []):
        report.errors.append(f"contract freeze: BREAKING {item.get('key')}: {item.get('message')}")
    if completed.returncode != 0 and not data.get("breaking"):
        report.errors.append(f"contract freeze check exited with {completed.returncode}")
    additive = counts.get("additive", 0)
    if additive:
        _final_or_warning(
            report,
            f"contract freeze: {additive} additive change(s) not in the v1 baseline; "
            "refresh it with check_contract_freeze.py --update",
        )


# ----------------------------------------------------------------------------- image pins


def _image_problem(ref: str) -> str | None:
    match = _ENV_DEFAULT_RE.match(ref)
    if match:
        ref = match.group(1)
    elif "${" in ref:
        return "image reference uses a variable without a pinned default"
    if "@sha256:" in ref:
        return None
    last = ref.rsplit("/", 1)[-1]
    if ":" not in last:
        return "image has no tag (implicit latest)"
    if last.rsplit(":", 1)[1] == "latest":
        return "image uses the 'latest' tag"
    return None


def _walk_images(node: object, found: list[str], default_tag: str | None = None) -> None:
    """Collect ``image:`` references; Helm-style ``{repository, tag}`` maps inherit ``default_tag``."""
    if isinstance(node, dict):
        image = node.get("image")
        if isinstance(image, str):
            found.append(image)
        elif isinstance(image, dict) and isinstance(image.get("repository"), str):
            tag = image.get("tag") or default_tag
            found.append(f"{image['repository']}:{tag}" if tag else image["repository"])
        for value in node.values():
            _walk_images(value, found, default_tag)
    elif isinstance(node, list):
        for value in node:
            _walk_images(value, found, default_tag)


class _TaggedLoader(yaml.SafeLoader):
    """Safe loader that tolerates Compose merge tags such as ``!reset`` and ``!override``."""


def _construct_tagged(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> object:
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_TaggedLoader.add_multi_constructor("!", _construct_tagged)


def check_images(root: Path, report: ReleaseReport) -> None:
    sources: dict[str, list[str]] = {}
    for dockerfile in (
        sorted((root / "infrastructure").rglob("*Dockerfile")) if (root / "infrastructure").is_dir() else []
    ):
        text = dockerfile.read_text(encoding="utf-8")
        stages: set[str] = set()
        refs: list[str] = []
        refs.extend(match.group(2) for match in _ARG_IMAGE_RE.finditer(text))
        for match in _FROM_RE.finditer(text):
            image, alias = match.group(1), match.group(2)
            if image.lower() != "scratch" and image not in stages and "$" not in image:
                refs.append(image)
            if alias:
                stages.add(alias)
        for match in re.finditer(r"--from=(\S+)", text):
            ref = match.group(1)
            if ref not in stages and not ref.isdigit() and "/" in ref:
                refs.append(ref)
        sources[dockerfile.relative_to(root).as_posix()] = refs
    yaml_files = [
        *sorted((root / "infrastructure" / "compose").glob("*.yaml")),
        *sorted((root / "infrastructure" / "helm").rglob("values*.yaml")),
    ]
    for path in yaml_files:
        if not path.is_file():
            continue
        found: list[str] = []
        try:
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=_TaggedLoader)  # noqa: S506
            # Helm charts: a top-level ``image.tag`` applies to every ``{repository}`` entry.
            root_image = data.get("image") if isinstance(data, dict) else None
            default_tag = root_image.get("tag") if isinstance(root_image, dict) else None
            _walk_images(data, found, default_tag if isinstance(default_tag, str) else None)
        except yaml.YAMLError as exc:
            report.errors.append(f"{path.relative_to(root).as_posix()}: invalid YAML ({type(exc).__name__})")
            continue
        sources[path.relative_to(root).as_posix()] = found
    for rel, refs in sources.items():
        report.images[rel] = refs
        for ref in refs:
            problem = _image_problem(ref)
            if problem:
                report.errors.append(f"{rel}: {ref}: {problem}")


# ----------------------------------------------------------------------------- inventory


def _component(ecosystem: str, name: str, version: str) -> dict[str, Any]:
    purl_name = name.replace("@", "%40") if ecosystem == "npm" else name
    purl = f"pkg:{ecosystem}/{purl_name}@{version}"
    return {"type": "library", "bom-ref": purl, "name": name, "version": version, "purl": purl}


def inventory_uv(path: Path) -> tuple[list[dict[str, Any]], int]:
    components: list[dict[str, Any]] = []
    local = 0
    for pkg in _toml(path).get("package", []):
        source = pkg.get("source", {})
        if any(key in source for key in ("editable", "virtual", "workspace", "directory", "path")):
            local += 1
            continue
        if isinstance(pkg.get("name"), str) and isinstance(pkg.get("version"), str):
            components.append(_component("pypi", pkg["name"], pkg["version"]))
    return components, local


def inventory_pnpm(path: Path) -> tuple[list[dict[str, Any]], int]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    components: list[dict[str, Any]] = []
    for key in (data.get("packages") or {}).keys():
        spec = str(key).lstrip("/").split("(", 1)[0]
        at = spec.rfind("@")
        if at <= 0:
            continue
        name, version = spec[:at], spec[at + 1 :]
        if version.startswith(("link:", "file:", "workspace:")):
            continue
        components.append(_component("npm", name, version))
    return components, 0


def inventory_cargo(path: Path) -> tuple[list[dict[str, Any]], int]:
    components: list[dict[str, Any]] = []
    local = 0
    for pkg in _toml(path).get("package", []):
        if "source" not in pkg:
            local += 1
            continue
        components.append(_component("cargo", pkg["name"], pkg["version"]))
    return components, local


def build_inventory(root: Path, out_dir: Path, report: ReleaseReport) -> None:
    lockfiles = (
        ("uv.lock", inventory_uv),
        ("pnpm-lock.yaml", inventory_pnpm),
        ("packages/engine-rs/Cargo.lock", inventory_cargo),
    )
    components: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    for rel, reader in lockfiles:
        path = root / rel
        if not path.is_file():
            summary[rel] = "absent"
            if rel == "uv.lock":
                report.errors.append("uv.lock missing: Python dependencies are not locked")
            else:
                report.warnings.append(f"{rel} absent: its ecosystem is not in the inventory")
            continue
        try:
            found, local = reader(path)
        except (tomllib.TOMLDecodeError, yaml.YAMLError, KeyError, TypeError) as exc:
            report.errors.append(f"{rel}: cannot parse lockfile ({type(exc).__name__})")
            continue
        summary[rel] = {"third_party": len(found), "workspace_members": local}
        components.extend(found)
    unique = {c["bom-ref"]: c for c in components}
    ordered = [unique[k] for k in sorted(unique)]
    serial = uuid.uuid5(uuid.NAMESPACE_URL, "bugclone:" + report.version + ":" + ",".join(sorted(unique)))
    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "component": {"type": "application", "name": "bugclone", "version": report.version},
            "properties": [
                {"name": "bugclone:inventory", "value": "lockfile-derived; licences resolved in release CI"}
            ],
        },
        "components": ordered,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"bugclone-{report.version}-inventory.cdx.json"
    out_file.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8", newline="\n")
    try:
        shown = out_file.relative_to(root).as_posix()
    except ValueError:
        shown = str(out_file)
    report.inventory = {"file": shown, "components": len(ordered), "lockfiles": summary}


# ----------------------------------------------------------------------------- driver


def default_version(root: Path) -> str:
    if (root / "package.json").is_file():
        value = _json(root / "package.json").get("version")
        if isinstance(value, str):
            return value
    if (root / "pyproject.toml").is_file():
        value = _toml(root / "pyproject.toml").get("project", {}).get("version")
        if isinstance(value, str):
            return value
    return ""


def dry_run(
    root: Path,
    *,
    version: str | None = None,
    final: bool = False,
    skip_drift: bool = False,
    out_dir: Path | None = None,
) -> ReleaseReport:
    report = ReleaseReport(version=version or default_version(root), final=final)
    if not _SEMVER_RE.match(report.version):
        report.errors.append(f"release version {report.version!r} is not a semantic version")
        return report
    collect_versions(root, report)
    check_changelog(root, report)
    check_contract_set(root, report)
    if skip_drift:
        report.warnings.append("contract drift and freeze checks skipped (--skip-drift)")
    else:
        check_drift(root, report)
        check_freeze(root, report)
    check_images(root, report)
    build_inventory(root, out_dir or root / "build" / "release", report)
    return report


def render(report: ReleaseReport) -> str:
    lines = [f"BugClone release dry run for {report.version}{' (final)' if report.final else ''}"]
    lines.append(f"  versions checked: {len(report.versions)}")
    lines.append(f"  image references checked: {sum(len(v) for v in report.images.values())}")
    if report.inventory:
        lines.append(
            f"  dependency inventory: {report.inventory['components']} component(s) -> {report.inventory['file']}"
        )
    if report.drift:
        lines.append(f"  contract drift: {'ok' if report.drift.get('ok') else 'FAILED'}")
    if report.contracts:
        lines.append(
            f"  contract set: CONTRACTS_VERSION {report.contracts.get('CONTRACTS_VERSION')}, "
            f"baseline {report.contracts.get('baseline')}"
        )
    if report.freeze:
        lines.append(
            f"  contract freeze: {'ok' if report.freeze.get('ok') else 'FAILED'} "
            f"({report.freeze.get('breaking', 0)} breaking, {report.freeze.get('additive', 0)} additive)"
        )
    lines.extend(f"WARNING: {w}" for w in report.warnings)
    lines.extend(f"ERROR: {e}" for e in report.errors)
    lines.append("Nothing was published, tagged, pushed or signed (dry run).")
    lines.append("OK" if not report.errors else f"FAILED with {len(report.errors)} error(s)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description="Verify release preconditions without publishing anything.")
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--version", help="expected release version (default: root package.json version)")
    parser.add_argument("--final", action="store_true", help="treat an Unreleased changelog entry as an error")
    parser.add_argument("--skip-drift", action="store_true", help="skip the contract drift and freeze checks")
    parser.add_argument("--out", type=Path, help="inventory output directory (default: build/release)")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    report = dry_run(root, version=args.version, final=args.final, skip_drift=args.skip_drift, out_dir=args.out)
    print(json.dumps(report.__dict__, indent=2) if args.json else render(report))
    return devlib.EXIT_OK if not report.errors else devlib.EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
