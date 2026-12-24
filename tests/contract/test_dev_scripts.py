# SPDX-License-Identifier: Apache-2.0
"""Developer and release scripts (``scripts/dev``): honest skip/blocked results, documentation
checks and the release dry run (Master §15.3, §17; FR-48, NFR-26, TH-10).

Scripts run as subprocesses with ``--root`` pointing at small fixture trees, so every failure mode
can be provoked without touching the real repository.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_CHECK = "scripts/dev/docs_check.py"
RELEASE = "scripts/dev/release_dry_run.py"
RUST = "scripts/dev/run_rust_tests.py"
JS = "scripts/dev/run_js_tests.py"
ENGINE = "scripts/dev/build_engine.py"
IMAGES = "scripts/dev/build_images.py"

EXIT_OK, EXIT_FAILED, EXIT_BLOCKED = 0, 1, 2

RunJson = Callable[..., tuple[int, dict[str, Any]]]


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _has(messages: list[str], *fragments: str) -> bool:
    return any(all(fragment in message for fragment in fragments) for message in messages)


@pytest.fixture
def docs_check_module(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "dev"))
    module = importlib.import_module("docs_check")
    yield module
    for name in ("docs_check", "devlib"):
        sys.modules.pop(name, None)


# ----------------------------------------------------------------------------- test runners


@pytest.mark.req("G-08", "FR-48")
def test_rust_tests_skip_without_engine_sources(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    proc = run_script(RUST, "--root", str(tmp_path))
    assert proc.returncode == EXIT_OK
    assert "SKIP" in proc.stdout and "Cargo.toml" in proc.stdout


@pytest.mark.req("G-08", "FR-48")
def test_rust_tests_blocked_without_cargo(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    _write(tmp_path, "packages/engine-rs/Cargo.toml", '[package]\nname = "x"\nversion = "0.9.0"\n')
    empty = tmp_path / "empty-home"
    empty.mkdir()
    env = {"PATH": str(Path(sys.executable).parent), "CARGO_HOME": str(empty), "HOME": str(empty)}
    if os.name == "nt":
        env["USERPROFILE"] = str(empty)
    proc = run_script(RUST, "--root", str(tmp_path), env=env)
    assert proc.returncode == EXIT_BLOCKED
    assert "BLOCKED" in proc.stderr and "rustup" in proc.stderr


@pytest.mark.req("G-08", "FR-48")
def test_rust_tests_docker_mode_blocked_without_docker(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    _write(tmp_path, "packages/engine-rs/Cargo.toml", '[package]\nname = "x"\nversion = "0.9.0"\n')
    env = {"PATH": str(Path(sys.executable).parent)}
    proc = run_script(RUST, "--root", str(tmp_path), "--mode", "docker", env=env)
    assert proc.returncode == EXIT_BLOCKED
    assert "BLOCKED" in proc.stderr and "docker CLI not found" in proc.stderr


@pytest.mark.req("G-08", "FR-48")
def test_js_tests_skip_without_workspace_packages(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    proc = run_script(JS, "--root", str(tmp_path))
    assert proc.returncode == EXIT_OK
    assert "SKIP" in proc.stdout


@pytest.mark.req("G-08", "FR-48")
def test_js_tests_blocked_without_installed_dependencies(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    _write(tmp_path, "pnpm-workspace.yaml", "packages:\n  - packages/*\n")
    _write(tmp_path, "packages/sdk/package.json", '{"name": "sdk", "version": "0.9.0"}\n')
    proc = run_script(JS, "--root", str(tmp_path))
    assert proc.returncode == EXIT_BLOCKED
    # Either pnpm is missing on this host or node_modules is absent; both are honest BLOCKED results.
    assert "BLOCKED" in proc.stderr
    assert "pnpm install" in proc.stderr or "corepack" in proc.stderr


@pytest.mark.req("G-08", "FR-48")
def test_engine_build_fails_clearly_without_sources(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    proc = run_script(ENGINE, "--root", str(tmp_path))
    assert proc.returncode == EXIT_FAILED
    assert "packages/engine-rs/Cargo.toml not found" in proc.stderr


# ----------------------------------------------------------------------------- image builds


@pytest.mark.req("TH-10", "NFR-26")
def test_image_build_dry_run_lists_commands_and_never_pushes(run_script: Callable[..., Any]) -> None:
    proc = run_script(IMAGES, "--dry-run", "--tag", "0.9.0-rc1")
    assert proc.returncode == EXIT_OK
    commands = [line for line in proc.stdout.splitlines() if line.startswith("DRY-RUN $ ")]
    assert len(commands) >= 4
    for name in ("api", "worker", "web", "mcp"):
        assert any(f"bugclone/{name}:0.9.0-rc1" in line for line in commands)
        assert any(f"{name}.Dockerfile" in line for line in commands)
    assert "push" not in proc.stdout.lower()


@pytest.mark.req("TH-10", "NFR-26")
@pytest.mark.parametrize("tag", ["latest", "bad tag", "-leading-dash"])
def test_image_build_refuses_unpinned_or_invalid_tags(tag: str, run_script: Callable[..., Any]) -> None:
    proc = run_script(IMAGES, "--dry-run", f"--tag={tag}")
    assert proc.returncode == EXIT_FAILED
    assert "--tag" in proc.stderr


@pytest.mark.req("G-08")
def test_image_build_skips_missing_dockerfiles(tmp_path: Path, run_script: Callable[..., Any]) -> None:
    proc = run_script(IMAGES, "--root", str(tmp_path), "--dry-run")
    assert proc.returncode == EXIT_OK
    assert "would build: nothing" in proc.stdout
    assert proc.stdout.count("SKIP:") == 6


# ----------------------------------------------------------------------------- docs_check


@pytest.mark.req("FR-48", "NFR-28")
def test_repository_documentation_passes(run_json: RunJson) -> None:
    code, report = run_json(DOCS_CHECK)
    assert code == EXIT_OK, report["errors"]
    assert report["files_checked"] > 50
    assert report["links_checked"] > 100


def _docs_tree(root: Path, required: tuple[str, ...]) -> None:
    for rel in required:
        _write(root, rel, f"# {Path(rel).stem}\n\nSee [the index](/docs/index.md#overview).\n")
    _write(root, "docs/index.md", "# Index\n\n## Overview\n\nWelcome. [Concepts](concepts.md#verdicts).\n")
    _write(root, "docs/concepts.md", "# Concepts\n\n## Verdicts\n\nText.\n")
    _write(root, "README.md", "# Project\n")


@pytest.mark.req("FR-48")
def test_docs_check_accepts_a_complete_tree(tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType) -> None:
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path), "--strict")
    assert code == EXIT_OK, report["errors"]
    assert report["warnings"] == []


@pytest.mark.req("FR-48", "G-08")
def test_docs_check_requires_the_section_17_release_documents(
    tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType
) -> None:
    # Master §17: maintainer docs, contribution guide, code of conduct, SECURITY.md, issue templates,
    # changelog, licence and known limitations must be present.
    section_17 = (
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "CHANGELOG.md",
        "LICENSE",
        "docs/known-limitations.md",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
    )
    assert set(section_17) <= set(docs_check_module.REQUIRED_DOCS)
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    (tmp_path / "docs/known-limitations.md").unlink()
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path))
    assert code != EXIT_OK
    assert _has(report["errors"], "docs/known-limitations.md")


@pytest.mark.req("FR-48")
def test_docs_check_reports_missing_docs_links_and_anchors(
    tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType
) -> None:
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    (tmp_path / "docs/benchmark.md").unlink()
    _write(
        tmp_path,
        "docs/cli.md",
        "# CLI\n\n[gone](missing.md) [anchor](concepts.md#no-such-heading) [outside](../../etc/passwd)\n"
        "[external](https://example.org/x) `[code](ignored.md)`\n\n```md\n[fenced](ignored.md)\n```\n",
    )
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path))
    assert code == EXIT_FAILED
    errors = report["errors"]
    assert _has(errors, "required document missing: docs/benchmark.md")
    assert _has(errors, "docs/cli.md:3", "broken link: missing.md")
    assert _has(errors, "missing anchor #no-such-heading in docs/concepts.md")
    assert _has(errors, "link escapes the repository")
    assert not _has(errors, "ignored.md")
    assert not _has(errors, "example.org")


@pytest.mark.req("FR-48", "NFR-28")
def test_docs_check_rejects_bom_and_crlf(tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType) -> None:
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    (tmp_path / "docs/api.md").write_bytes(b"\xef\xbb\xbf# API\n")
    (tmp_path / "docs/troubleshooting.md").write_bytes(b"# Troubleshooting\r\n\r\nText.\r\n")
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path))
    assert code == EXIT_FAILED
    assert _has(report["errors"], "docs/api.md", "BOM")
    assert _has(report["errors"], "docs/troubleshooting.md", "CRLF")


@pytest.mark.req("SDD-06")
def test_docs_check_strict_mode_requires_integrator_docs(
    tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType
) -> None:
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    (tmp_path / "README.md").unlink()
    lenient_code, lenient = run_json(DOCS_CHECK, "--root", str(tmp_path))
    strict_code, strict = run_json(DOCS_CHECK, "--root", str(tmp_path), "--strict")
    assert lenient_code == EXIT_OK and _has(lenient["warnings"], "README.md")
    assert strict_code == EXIT_FAILED and _has(strict["errors"], "README.md")


@pytest.mark.req("FR-48", "SDD-01")
def test_docs_check_needs_no_internal_specification_and_skips_its_checkout(
    tmp_path: Path, run_json: RunJson, docs_check_module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Master, the decision register and the agent rules are internal: never required public documents.
    assert not [d for d in docs_check_module.REQUIRED_DOCS if d.startswith(("docs/specifications/", ".specify/"))]
    assert "AGENTS.md" not in docs_check_module.INTEGRATOR_DOCS
    monkeypatch.delenv("BUGCLONE_INTERNAL_DIR", raising=False)
    _docs_tree(tmp_path, docs_check_module.REQUIRED_DOCS)
    _write(tmp_path, "internal/docs/specifications/decisions.md", "# Decisions\n\n[relative](../../specs/x.md)\n")
    _write(tmp_path, "kitchen/AGENTS.md", "# Rules\n\n[gone](missing.md)\n")
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path), "--strict")
    assert code == EXIT_FAILED and _has(report["errors"], "kitchen/AGENTS.md", "broken link")
    assert not _has(report["errors"], "internal/")
    code, report = run_json(DOCS_CHECK, "--root", str(tmp_path), "--strict", env={"BUGCLONE_INTERNAL_DIR": "kitchen"})
    assert code == EXIT_OK, report["errors"]


@pytest.mark.req("FR-48")
def test_github_slugs_match_heading_anchors(docs_check_module: ModuleType) -> None:
    slug = docs_check_module.github_slug
    assert slug("Project, members and roles") == "project-members-and-roles"
    assert slug("MCP over HTTP") == "mcp-over-http"
    assert slug("Exit codes") == "exit-codes"
    assert slug("Use [links](x.md) and <b>html</b>") == "use-links-and-html"
    assert slug("Быстрый старт") == "быстрый-старт"


# ----------------------------------------------------------------------------- release dry run


UV_LOCK = """version = 1
requires-python = ">=3.12"

[[package]]
name = "bugclone-domain"
version = "0.9.0"
source = { editable = "packages/domain" }

[[package]]
name = "pydantic"
version = "2.12.4"
source = { registry = "https://pypi.org/simple" }
"""


@pytest.fixture
def release_root(tmp_path: Path) -> Path:
    root = tmp_path / "release"
    _write(root, "pyproject.toml", '[project]\nname = "bugclone-workspace"\nversion = "0.9.0"\n')
    _write(root, "package.json", '{"name": "bugclone", "version": "0.9.0", "private": true}\n')
    _write(root, "uv.lock", UV_LOCK)
    _write(root, "CHANGELOG.md", "# Changelog\n\n## [0.9.0] - Unreleased\n\n### Added\n\n- Things.\n")
    _write(
        root,
        "infrastructure/docker/api.Dockerfile",
        "ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32\nFROM ${UV_IMAGE} AS uv\n"
        "FROM python:3.12.12-slim-bookworm AS build\nCOPY --from=uv /uv /bin/uv\n"
        "FROM build AS runtime\n",
    )
    _write(
        root,
        "infrastructure/compose/compose.local.yaml",
        "services:\n  db:\n    image: postgres:16.16-alpine\n"
        "  api:\n    image: ${BUGCLONE_API_IMAGE:-bugclone/api:dev}\n    ports: !reset []\n",
    )
    _write(
        root,
        "infrastructure/helm/bugclone/Chart.yaml",
        'apiVersion: v2\nname: bugclone\nversion: 0.9.0\nappVersion: "0.9.0"\n',
    )
    _write(
        root,
        "infrastructure/helm/bugclone/values.yaml",
        'image:\n  tag: "0.9.0"\napi:\n  image:\n    repository: bugclone/api\n'
        "postgresql:\n  image:\n    repository: postgres\n    tag: 16.16-alpine\n",
    )
    return root


def _release(run_json: RunJson, root: Path, *args: str) -> tuple[int, dict[str, Any]]:
    return run_json(RELEASE, "--root", str(root), "--skip-drift", "--out", str(root / "out"), *args)


@pytest.mark.req("NFR-26", "TH-10", "G-08")
def test_release_dry_run_passes_and_writes_inventory(release_root: Path, run_json: RunJson) -> None:
    code, report = _release(run_json, release_root)
    assert code == EXIT_OK, report["errors"]
    assert report["version"] == "0.9.0"
    assert set(report["versions"]) >= {"pyproject.toml", "package.json", "helm Chart.yaml version"}
    assert _has(report["warnings"], "[0.9.0] is marked Unreleased")
    images = report["images"]
    assert images["infrastructure/docker/api.Dockerfile"] == [
        "ghcr.io/astral-sh/uv:0.11.32",
        "python:3.12.12-slim-bookworm",
    ]
    assert "bugclone/api:0.9.0" in images["infrastructure/helm/bugclone/values.yaml"]
    bom = json.loads((release_root / "out" / "bugclone-0.9.0-inventory.cdx.json").read_text(encoding="utf-8"))
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.6"
    assert [c["purl"] for c in bom["components"]] == ["pkg:pypi/pydantic@2.12.4"]
    assert report["inventory"]["lockfiles"]["uv.lock"] == {"third_party": 1, "workspace_members": 1}


@pytest.mark.req("NFR-26")
def test_release_dry_run_final_rejects_unreleased_changelog(release_root: Path, run_json: RunJson) -> None:
    code, report = _release(run_json, release_root, "--final")
    assert code == EXIT_FAILED
    assert _has(report["errors"], "[0.9.0] is marked Unreleased")


@pytest.mark.req("NFR-26")
def test_release_dry_run_detects_version_mismatch(release_root: Path, run_json: RunJson) -> None:
    _write(release_root, "package.json", '{"name": "bugclone", "version": "0.8.0"}\n')
    code, report = _release(run_json, release_root, "--version", "0.9.0")
    assert code == EXIT_FAILED
    assert _has(report["errors"], "version mismatch: package.json = '0.8.0'")


@pytest.mark.req("NFR-26")
def test_release_dry_run_requires_changelog_entry(release_root: Path, run_json: RunJson) -> None:
    _write(release_root, "CHANGELOG.md", "# Changelog\n\n## [0.8.0] - 2026-01-01\n")
    code, report = _release(run_json, release_root)
    assert code == EXIT_FAILED
    assert _has(report["errors"], "no '## [0.9.0]' entry")


@pytest.mark.req("NFR-26")
def test_release_dry_run_rejects_non_semver(release_root: Path, run_json: RunJson) -> None:
    code, report = _release(run_json, release_root, "--version", "next")
    assert code == EXIT_FAILED
    assert _has(report["errors"], "not a semantic version")


@pytest.mark.req("TH-10", "NFR-26")
@pytest.mark.parametrize(
    ("image", "problem"),
    [
        ("postgres:latest", "'latest' tag"),
        ("postgres", "no tag"),
        ("${DB_IMAGE}", "variable without a pinned default"),
        ("${DB_IMAGE:-postgres}", "no tag"),
    ],
)
def test_release_dry_run_rejects_unpinned_images(
    image: str, problem: str, release_root: Path, run_json: RunJson
) -> None:
    _write(release_root, "infrastructure/compose/compose.extra.yaml", f"services:\n  db:\n    image: {image}\n")
    code, report = _release(run_json, release_root)
    assert code == EXIT_FAILED
    assert _has(report["errors"], "compose.extra.yaml", problem)


@pytest.mark.req("TH-10", "NFR-26")
def test_release_dry_run_accepts_digest_pins(release_root: Path, run_json: RunJson) -> None:
    digest = "postgres@sha256:" + "a" * 64
    _write(release_root, "infrastructure/compose/compose.extra.yaml", f"services:\n  db:\n    image: {digest}\n")
    code, report = _release(run_json, release_root)
    assert code == EXIT_OK, report["errors"]


@pytest.mark.req("TH-10", "NFR-26")
def test_release_dry_run_checks_dockerfile_arg_pins(release_root: Path, run_json: RunJson) -> None:
    _write(release_root, "infrastructure/docker/web.Dockerfile", "ARG NODE_IMAGE=node:latest\nFROM ${NODE_IMAGE}\n")
    code, report = _release(run_json, release_root)
    assert code == EXIT_FAILED
    assert _has(report["errors"], "web.Dockerfile", "node:latest")


@pytest.mark.req("NFR-26")
def test_release_dry_run_requires_python_lockfile(release_root: Path, run_json: RunJson) -> None:
    (release_root / "uv.lock").unlink()
    code, report = _release(run_json, release_root)
    assert code == EXIT_FAILED
    assert _has(report["errors"], "uv.lock missing")


def _contracts(root: Path, contracts: str, baseline: str | None) -> None:
    _write(
        root,
        "packages/domain/src/bugclone_domain/version.py",
        f'TOOL_VERSION = "{_version(root)}"\nCONTRACTS_VERSION = "{contracts}"\n',
    )
    if baseline is not None:
        _write(
            root,
            "specs/026-benchmark-final-release/contracts/v1/versions.json",
            json.dumps({"contracts_version": baseline, "protocols": {}, "rest_base_paths": ["/api/v1"]}) + "\n",
        )


def _version(root: Path) -> str:
    return str(json.loads((root / "package.json").read_text(encoding="utf-8"))["version"])


def _bump(root: Path, version: str) -> None:
    for rel in ("pyproject.toml", "package.json", "infrastructure/helm/bugclone/Chart.yaml", "CHANGELOG.md"):
        path = root / rel
        path.write_text(path.read_text(encoding="utf-8").replace("0.9.0", version), encoding="utf-8", newline="\n")


@pytest.mark.req("NFR-21", "NFR-26")
def test_release_dry_run_accepts_a_pre_1_0_contract_set(release_root: Path, run_json: RunJson) -> None:
    _contracts(release_root, "0.13", "0.13")
    code, report = _release(run_json, release_root)
    assert code == EXIT_OK, report["errors"]
    assert report["contracts"] == {"CONTRACTS_VERSION": "0.13", "baseline": "0.13"}


@pytest.mark.req("NFR-21", "NFR-26")
def test_release_dry_run_requires_contract_major_1_for_release_1_0(release_root: Path, run_json: RunJson) -> None:
    _bump(release_root, "1.0.0")
    _contracts(release_root, "0.13", "0.13")
    code, report = _release(run_json, release_root)
    assert code == EXIT_FAILED
    assert _has(report["errors"], "CONTRACTS_VERSION = '0.13'", "must equal the release's (1)")


@pytest.mark.req("NFR-21", "NFR-26")
def test_release_dry_run_accepts_the_1_0_release_commit(release_root: Path, run_json: RunJson) -> None:
    _bump(release_root, "1.0.0")
    _contracts(release_root, "1.0", "1.0")
    code, report = _release(run_json, release_root, "--version", "1.0.0")
    assert code == EXIT_OK, report["errors"]


@pytest.mark.req("NFR-21", "NFR-26")
def test_release_dry_run_final_requires_a_refreshed_baseline(release_root: Path, run_json: RunJson) -> None:
    _bump(release_root, "1.0.0")
    _contracts(release_root, "1.0", "0.13")
    code, report = _release(run_json, release_root)
    assert code == EXIT_OK, report["errors"]
    assert _has(report["warnings"], "baseline records contracts_version '0.13'")
    code, report = _release(run_json, release_root, "--final")
    assert code == EXIT_FAILED
    assert _has(report["errors"], "baseline records contracts_version '0.13'", "--update")


@pytest.mark.req("NFR-26", "TH-10", "SDD-04")
def test_repository_release_dry_run_passes(tmp_path: Path, run_json: RunJson) -> None:
    code, report = run_json(RELEASE, "--out", str(tmp_path))
    assert code == EXIT_OK, report["errors"]
    assert report["drift"]["ok"] is True
    assert report["freeze"]["ok"] is True and report["freeze"]["breaking"] == 0
    assert report["contracts"]["CONTRACTS_VERSION"] == report["contracts"]["baseline"]
    assert report["inventory"]["components"] > 0
    assert all(value == report["version"] for value in report["versions"].values())
