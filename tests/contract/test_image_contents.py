# SPDX-License-Identifier: Apache-2.0
"""Contents of the product images and of the team overlay's Temporal services (NFR-26).

The image scans of 2026-12-24 (image-scan runs 51582288513 and 51585484931) left HIGH and CRITICAL
findings that an upstream release fixes:

* `browser-runner`: the npm CLI of the Playwright base image, whose bundled `tar` had 22 HIGH findings
  with a fixed version. The executor runs `node` only, so the runtime stage ships no package manager;
  production dependencies are installed in a separate stage.
* `worker`: the Go tools it bundles are pinned exactly (kubectl by URL and checksum, the Docker CLI
  image by index digest) so that a bump is a reviewed change.
* the team overlay: `temporalio/auto-setup` was discontinued after 1.29.7, whose Temporal binaries
  carry CRITICAL findings fixed in later releases. The overlay runs `temporalio/server` and does the
  schema and namespace setup with one-shot `temporalio/admin-tools` jobs of the same release. Both
  are pinned by index digest, so that a bump (1.30.10 -> 1.31.7 for the Go and x/net fixes of the
  image scan) is a reviewed change.
* the third-party images that the Compose files pin but BugClone does not build (PostgreSQL, Caddy,
  Temporal UI, Grafana, Prometheus, the OpenTelemetry Collector) carry a tag and an index digest, so a
  rebuilt upstream tag cannot change what an installation runs and every re-pin is a reviewed change
  (decision DEC-028). The Helm chart and the Docker-marked tests use the same pins.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_RUNNER = REPO_ROOT / "infrastructure" / "runner-images" / "browser-runner" / "Dockerfile"
WORKER = REPO_ROOT / "infrastructure" / "docker" / "worker.Dockerfile"
COMPOSE_DIR = REPO_ROOT / "infrastructure" / "compose"
HELM_VALUES = REPO_ROOT / "infrastructure" / "helm" / "bugclone" / "values.yaml"
TOOL_IMAGE_FILES = (REPO_ROOT / "tests" / "contract" / "conftest.py", REPO_ROOT / "tests" / "e2e" / "test_team_e2e.py")
#: BugClone's own images: local builds and the published copies that compose.release.yaml pins.
BUGCLONE_IMAGE_PREFIXES = ("bugclone/", "ghcr.io/elmarnazarov/bugclone/")
PINNED_RE = re.compile(r"[a-z0-9][a-z0-9./-]*:[A-Za-z0-9][A-Za-z0-9._-]*@sha256:[0-9a-f]{64}")

LoadYaml = Callable[[Path], Any]


def _stage(path: Path, name: str) -> str:
    """The instructions of one build stage, continuation lines joined."""
    text = path.read_text(encoding="utf-8").replace("\\\n", " ")
    for stage in re.split(r"^FROM\s+\S+\s+AS\s+", text, flags=re.MULTILINE)[1:]:
        if stage.split(None, 1)[0] == name:
            return stage
    raise AssertionError(f"stage {name!r} missing in {path.name}")


@pytest.mark.req("NFR-26")
def test_browser_runner_runtime_ships_no_package_manager() -> None:
    runtime = _stage(BROWSER_RUNNER, "runtime")
    for path in ("/usr/local/lib/node_modules/npm", "/usr/local/bin/npm", "/usr/local/bin/npx"):
        assert re.search(rf"rm -rf [^;&|]*{re.escape(path)}(\s|$)", runtime), f"{path} must be removed"
    assert "command -v npm || command -v npx" in runtime, "the build must fail when npm is still on PATH"
    assert not re.search(r"^RUN\s+npm\b", runtime, flags=re.MULTILINE), "the runtime stage must not run npm"
    assert "COPY --from=deps /opt/bugclone/browser-runner/node_modules" in runtime
    assert "npm install --omit=dev --ignore-scripts --no-package-lock" in _stage(BROWSER_RUNNER, "deps")
    entry = [line for line in runtime.splitlines() if line.startswith(("ENTRYPOINT", "CMD"))]
    assert entry and not [line for line in entry if "npm" in line or "npx" in line], entry


@pytest.mark.req("NFR-26", "TH-10")
def test_worker_go_tools_are_pinned_exactly() -> None:
    text = WORKER.read_text(encoding="utf-8")
    assert re.search(r"^ARG DOCKER_CLI_IMAGE=docker:\d+\.\d+\.\d+-cli@sha256:[0-9a-f]{64}$", text, re.MULTILINE)
    kubectl = re.search(
        r"^ADD --checksum=sha256:[0-9a-f]{64} --chmod=0755 \\\n\s+https://dl\.k8s\.io/release/v\d+\.\d+\.\d+/bin/linux/amd64/kubectl ",
        text,
        re.MULTILINE,
    )
    assert kubectl, "kubectl must be downloaded from an exact release with a checksum"


@pytest.mark.req("NFR-26", "FR-47")
def test_team_overlay_runs_temporal_server_with_setup_jobs_of_the_same_release(load_yaml: LoadYaml) -> None:
    team = load_yaml(COMPOSE_DIR / "compose.team.yaml")
    services = team["services"]
    images = {name: str(service.get("image", "")) for name, service in services.items()}
    assert not [image for image in images.values() if "temporalio/auto-setup" in image]
    server = re.fullmatch(r"temporalio/server:(\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}", images["temporal"])
    assert server, f"temporalio/server must be pinned by tag and digest: {images['temporal']}"
    for job in ("temporal-schema", "temporal-namespace"):
        assert re.fullmatch(
            rf"temporalio/admin-tools:{re.escape(server.group(1))}@sha256:[0-9a-f]{{64}}", images[job]
        ), job
        assert services[job]["restart"] == "no", job
        assert services[job]["networks"] == ["temporal"], job

    def after(name: str) -> dict[str, str]:
        return {dep: spec["condition"] for dep, spec in services[name]["depends_on"].items()}

    assert after("temporal-schema") == {"temporal-db": "service_healthy"}
    assert after("temporal") == {"temporal-schema": "service_completed_successfully"}
    assert after("temporal-namespace") == {"temporal": "service_healthy"}
    for name in ("api", "worker", "temporal-ui"):
        assert after(name).get("temporal-namespace") == "service_completed_successfully", name

    schema = "\n".join(services["temporal-schema"]["command"])
    for step in ("--db temporal setup-schema", "--db temporal update-schema", "--db temporal_visibility update-schema"):
        assert step in schema, step
    namespace = "\n".join(services["temporal-namespace"]["command"])
    expected = team["x-team-env"]["BUGCLONE_TEMPORAL_NAMESPACE"]
    assert f"namespace create --namespace {expected} " in namespace

    volumes = services["temporal"]["volumes"]
    assert volumes == ["./temporal-dynamicconfig.yaml:/etc/temporal/config/dynamicconfig/docker.yaml:ro"]
    assert (COMPOSE_DIR / "temporal-dynamicconfig.yaml").is_file()
    assert "TEMPORAL_DB_PASSWORD:?" in services["temporal-schema"]["environment"]["SQL_PASSWORD"]


def _third_party_compose_images(load_yaml: LoadYaml) -> dict[str, str]:
    """``<file>:<service>`` -> image of every Compose service that does not run a BugClone image."""
    found: dict[str, str] = {}
    for path in sorted(COMPOSE_DIR.glob("compose.*.yaml")):
        for name, service in (load_yaml(path).get("services") or {}).items():
            image = (service or {}).get("image") if isinstance(service, dict) else None
            if isinstance(image, str) and "${" not in image and not image.startswith(BUGCLONE_IMAGE_PREFIXES):
                found[f"{path.name}:{name}"] = image
    return found


@pytest.mark.req("NFR-26", "TH-10")
def test_every_third_party_compose_image_is_pinned_by_tag_and_digest(load_yaml: LoadYaml) -> None:
    images = _third_party_compose_images(load_yaml)
    repos = {image.split(":", 1)[0] for image in images.values()}
    expected = {
        "postgres",
        "caddy",
        "temporalio/server",
        "temporalio/admin-tools",
        "temporalio/ui",
        "grafana/grafana",
        "prom/prometheus",
        "otel/opentelemetry-collector-contrib",
    }
    assert expected <= repos, f"third-party images missing from the scan: {sorted(expected - repos)}"
    unpinned = {where: image for where, image in images.items() if not PINNED_RE.fullmatch(image)}
    assert not unpinned, f"third-party Compose images must be pinned by tag and index digest: {unpinned}"
    by_repo: dict[str, set[str]] = {}
    for image in images.values():
        by_repo.setdefault(image.split(":", 1)[0], set()).add(image)
    drift = {repo: sorted(refs) for repo, refs in by_repo.items() if len(refs) > 1 and repo != "temporalio/admin-tools"}
    assert not drift, f"one pin per third-party image across the Compose files: {drift}"


@pytest.mark.req("NFR-26", "TH-10")
def test_helm_and_docker_tests_use_the_compose_pins(load_yaml: LoadYaml) -> None:
    pins = {image.split(":", 1)[0]: image for image in _third_party_compose_images(load_yaml).values()}
    assert load_yaml(HELM_VALUES)["postgresql"]["image"] == pins["postgres"]
    for path in TOOL_IMAGE_FILES:
        text = path.read_text(encoding="utf-8")
        for repo in ("caddy", "prom/prometheus", "otel/opentelemetry-collector-contrib"):
            for ref in re.findall(rf'"({re.escape(repo)}:[^"]+)"', text):
                assert ref == pins[repo], f"{path.name}: {ref} differs from the Compose pin {pins[repo]}"
