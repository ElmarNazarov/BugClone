# SPDX-License-Identifier: Apache-2.0
"""Quick install from the released images: compose.release.yaml, install.sh, pin_release_compose.py.

The release compose file must run the same stack as compose.local.yaml with the same security settings,
from the published images pinned by the product version and a digest, without anything from the
repository checkout (G-08, T-30, FP-30, TH-10, NFR-26, TH-03, NFR-25).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_DIR = REPO_ROOT / "infrastructure" / "compose"
RELEASE = COMPOSE_DIR / "compose.release.yaml"
LOCAL = COMPOSE_DIR / "compose.local.yaml"
INSTALLER = REPO_ROOT / "scripts" / "install" / "install.sh"
PIN_SCRIPT = REPO_ROOT / "scripts" / "dev" / "pin_release_compose.py"
REGISTRY = "ghcr.io/elmarnazarov/bugclone"
DOCKER_SOCKET = "/var/run/docker.sock"
#: compose.local.yaml variables that choose an image; the release file pins them instead.
IMAGE_VARS = {
    "BUGCLONE_RUNNER_IMAGE": "runner",
    "BUGCLONE_BROWSER_IMAGE": "browser-runner",
    "BUGCLONE_MEDIA_IMAGE": "media-tools",
    "BUGCLONE_FAULT_PROXY_IMAGE": "fault-proxy",
}
SERVICE_IMAGES = {"migrate": "api", "api": "api", "worker": "worker", "web": "web", "mcp": "mcp"}

LoadYaml = Callable[[Path], Any]


def _module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _product_images() -> set[str]:
    scripts = str(REPO_ROOT / "scripts" / "dev")
    sys.path.insert(0, scripts)
    try:
        build_images = _module(REPO_ROOT / "scripts" / "dev" / "build_images.py", "_bc_build_images")
    finally:
        sys.path.remove(scripts)
    return {spec.name for spec in build_images.IMAGES}


def _product_version() -> str:
    return str(tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])


def _released_versions() -> list[str]:
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    return re.findall(r"^## \[([0-9]+\.[0-9]+\.[0-9]+)\] - \d{4}-\d{2}-\d{2}$", text, re.MULTILINE)


def _pins(load_yaml: LoadYaml) -> dict[str, str]:
    pins = load_yaml(RELEASE)["x-bugclone-images"]
    assert isinstance(pins, dict)
    return {str(k): str(v) for k, v in pins.items()}


def _pin_re(name: str, version: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(REGISTRY)}/{re.escape(name)}:{re.escape(version)}@sha256:[0-9a-f]{{64}}")


# ----------------------------------------------------------------------------- compose.release.yaml


@pytest.mark.req("G-08", "FP-30", "TH-10", "NFR-26")
def test_release_compose_pins_every_product_image_by_version_and_digest(load_yaml: LoadYaml) -> None:
    pins = _pins(load_yaml)
    assert set(pins) == _product_images(), "x-bugclone-images must pin every image of scripts/dev/build_images.py"
    versions = {ref.split(":", 1)[1].split("@", 1)[0] for ref in pins.values()}
    assert len(versions) == 1, f"every product image must pin the same release: {sorted(versions)}"
    pinned = versions.pop()
    for name, ref in pins.items():
        assert _pin_re(name, pinned).fullmatch(ref), f"{name}: {ref} is not {REGISTRY}/{name}:<version>@sha256:<digest>"
    product = _product_version()
    if pinned != product:
        released = _released_versions()
        # Between the release commit and the publication of X.Y.Z only the previous release has digests.
        if pinned in released and product in released and released.index(pinned) == released.index(product) + 1:
            pytest.skip(
                f"compose.release.yaml pins {pinned}; pin {product} once it is published "
                "(scripts/dev/pin_release_compose.py, docs/operations/release.md)"
            )
        pytest.fail(f"compose.release.yaml pins {pinned}, the product version is {product}")


@pytest.mark.req("G-08", "TH-03", "NFR-25")
def test_release_compose_is_the_local_stack_with_pinned_images(load_yaml: LoadYaml) -> None:
    pins = _pins(load_yaml)
    release, local = load_yaml(RELEASE), load_yaml(LOCAL)
    assert release["name"] == local["name"]
    assert release["networks"] == local["networks"] and release["volumes"] == local["volumes"]
    assert set(release["services"]) == set(local["services"])
    for name, service in release["services"].items():
        mine, theirs = copy.deepcopy(service), copy.deepcopy(local["services"][name])
        theirs.pop("build", None)
        expected = pins[SERVICE_IMAGES[name]] if name in SERVICE_IMAGES else theirs["image"]
        assert mine.pop("image") == expected, name
        theirs.pop("image")
        env, local_env = mine.get("environment") or {}, theirs.get("environment") or {}
        for var, image in IMAGE_VARS.items():
            if var in local_env:
                assert env.get(var) == pins[image], f"{name}: {var}"
                local_env.pop(var)
            if var in env:
                assert env.pop(var) == pins[image], f"{name}: {var}"
        assert mine == theirs, f"{name} differs from compose.local.yaml beyond its images"


@pytest.mark.req("G-08", "T-30", "TH-03", "NFR-25")
def test_release_compose_needs_no_source_checkout(load_yaml: LoadYaml) -> None:
    raw = RELEASE.read_text(encoding="utf-8")
    assert "../" not in raw.split("\nname:", 1)[1], "no path into the repository"
    for name, service in load_yaml(RELEASE)["services"].items():
        for key in ("build", "env_file", "configs", "secrets", "extends"):
            assert key not in service, f"{name}: {key} needs files from the checkout"
        for volume in service.get("volumes") or []:
            source = volume.split(":", 1)[0] if isinstance(volume, str) else str(volume.get("source", ""))
            assert source in ("bugclone-home", "metadata-db") or (name == "worker" and source == DOCKER_SOCKET), (
                f"{name}: {volume} is a bind mount"
            )
        for port in service.get("ports") or []:
            assert str(port).startswith("127.0.0.1:"), f"{name}: {port}"


# ----------------------------------------------------------------------------- install.sh


@pytest.mark.req("G-08", "FP-30", "TH-10")
def test_installer_agrees_with_the_compose_file_and_the_release_signer(load_yaml: LoadYaml) -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n") and "\r\n" not in text

    def var(name: str) -> str:
        match = re.search(rf'^{name}="([^"]*)"$', text, re.MULTILINE)
        assert match, name
        return match.group(1)

    assert set(var("PRODUCT_IMAGES").split()) == _product_images()
    assert set(var("SANDBOX_IMAGES").split()) == set(IMAGE_VARS.values())
    default = re.search(r'^VERSION="\$\{BUGCLONE_VERSION:-([0-9.]+)\}"$', text, re.MULTILINE)
    assert default and {ref.split(":", 1)[1].split("@", 1)[0] for ref in _pins(load_yaml).values()} == {
        default.group(1)
    }
    release_verify = _module(REPO_ROOT / "scripts" / "dev" / "release_verify.py", "_bc_release_verify")
    assert var("ISSUER") == release_verify.ISSUER
    assert release_verify.certificate_identity("$REPO", "refs/tags/$TAG") == var("IDENTITY")
    assert var("COMPOSE_PATH") == RELEASE.relative_to(REPO_ROOT).as_posix()
    # Never pipes a download into a shell, never evaluates text, writes the token only to its file.
    assert not re.search(r"\|\s*(ba|z)?sh\b", text) and not re.search(r"^\s*eval\b", text, re.MULTILINE)
    assert "operator_token.py --name quick-install" in text and '> "$NEW"' in text


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_bytes(f"#!/bin/sh\n{body}\n".encode())
    path.chmod(0o755)


@pytest.fixture
def installer(tmp_path: Path) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run install.sh with stub docker, curl and cosign (they log their argv; nothing leaves the host)."""
    sh = shutil.which("sh")
    grep = shutil.which("grep")
    if sh is None or grep is None:
        pytest.skip("a POSIX sh with grep is needed to run scripts/install/install.sh")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "calls.log"
    _stub(stubs, "docker", f'echo "docker $*" >> "{log.as_posix()}"')
    _stub(stubs, "curl", f'echo "curl $*" >> "{log.as_posix()}"; exit 1')
    _stub(stubs, "cosign", f'echo "cosign $*" >> "{log.as_posix()}"; exit "${{COSIGN_EXIT:-0}}"')
    path = os.pathsep.join(
        dict.fromkeys([str(stubs), str(Path(sh).parent), str(Path(grep).parent), "/usr/bin", "/bin"])
    )

    def run(*args: str, compose: Path = RELEASE, cosign_exit: int = 0) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": path,
            "HOME": str(tmp_path),
            "BUGCLONE_HOME": str(tmp_path / "home"),
            "COSIGN_EXIT": str(cosign_exit),
        }
        for key in ("SYSTEMROOT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        argv = [sh, INSTALLER.as_posix(), "--compose-file", compose.as_posix(), "--no-start", *args]
        proc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=120, check=False)
        proc.calls = log.read_text(encoding="utf-8") if log.is_file() else ""  # type: ignore[attr-defined]
        return proc

    return run


@pytest.mark.req("G-08", "T-30", "FP-30", "TH-10")
def test_installer_verifies_every_pinned_image_with_the_release_identity(
    installer: Callable[..., subprocess.CompletedProcess[str]], load_yaml: LoadYaml
) -> None:
    proc = installer()
    assert proc.returncode == 0, proc.stderr
    calls = [line for line in proc.calls.splitlines() if line.startswith("cosign ")]  # type: ignore[attr-defined]
    pins = _pins(load_yaml)
    version = next(iter(pins.values())).split(":", 1)[1].split("@", 1)[0]
    identity = f"https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/v{version}"
    assert sorted(call.rsplit(" ", 1)[1] for call in calls) == sorted(pins.values())
    for call in calls:
        assert (
            f"--certificate-identity {identity} --certificate-oidc-issuer https://token.actions.githubusercontent.com"
            in call
        )
    assert "docker compose" not in proc.calls.replace("docker compose version", "")  # type: ignore[attr-defined]
    assert "curl " not in proc.calls  # type: ignore[attr-defined]


@pytest.mark.req("G-08", "FP-30", "TH-10", "NFR-26")
@pytest.mark.parametrize(
    "tamper",
    ["other-version", "tag-only", "extra-image", "bad-signature"],
)
def test_installer_refuses_a_compose_file_it_cannot_trust(
    tamper: str, installer: Callable[..., subprocess.CompletedProcess[str]], tmp_path: Path
) -> None:
    text = RELEASE.read_text(encoding="utf-8")
    cosign_exit = 0
    if tamper == "other-version":
        text = text.replace("/api:1.", "/api:9.", 1)
    elif tamper == "tag-only":
        text = re.sub(r"(/web:[0-9.]+)@sha256:[0-9a-f]{64}", r"\1", text, count=1)
    elif tamper == "extra-image":
        text = text.replace("  mcp:\n    image: *mcp-image\n", "  mcp:\n    image: example.invalid/mcp:1\n", 1)
    else:
        cosign_exit = 1
    compose = tmp_path / "compose.release.yaml"
    compose.write_bytes(text.encode("utf-8"))
    proc = installer(compose=compose, cosign_exit=cosign_exit)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "ERROR:" in proc.stderr
    assert not (tmp_path / "home" / "release" / "compose.yaml").exists(), "a refused file must not be installed"


# ----------------------------------------------------------------------------- pin_release_compose.py


def _manifest(tmp_path: Path, version: str, names: set[str]) -> Path:
    images = [
        {"name": n, "repository": f"bugclone/{n}", "digest": "sha256:" + f"{i:x}" * 64}
        for i, n in enumerate(sorted(names), 1)
    ]
    path = tmp_path / "release-manifest.json"
    path.write_text(json.dumps({"version": version, "images": images}), encoding="utf-8")
    return path


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel in ("infrastructure/compose/compose.release.yaml", "scripts/install/install.sh"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / rel, root / rel)
    return root


def _pin(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PIN_SCRIPT), *args], capture_output=True, text=True, timeout=60, check=False
    )


@pytest.mark.req("G-08", "FP-30", "TH-10")
def test_pin_script_repins_compose_and_installer_from_the_release_manifest(tmp_path: Path, load_yaml: LoadYaml) -> None:
    root = _tree(tmp_path)
    manifest = _manifest(tmp_path, "7.8.9", _product_images())
    assert _pin("--manifest", str(manifest), "--root", str(root), "--check").returncode == 1
    proc = _pin("--manifest", str(manifest), "--root", str(root))
    assert proc.returncode == 0, proc.stderr
    pins = load_yaml(root / "infrastructure/compose/compose.release.yaml")["x-bugclone-images"]
    digests = {i["name"]: i["digest"] for i in json.loads(manifest.read_text(encoding="utf-8"))["images"]}
    assert pins == {n: f"{REGISTRY}/{n}:7.8.9@{d}" for n, d in digests.items()}
    text = (root / "infrastructure/compose/compose.release.yaml").read_text(encoding="utf-8")
    assert "release.yml@refs/tags/v7.8.9" in text and "refs/tags/v1." not in text
    assert 'VERSION="${BUGCLONE_VERSION:-7.8.9}"' in (root / "scripts/install/install.sh").read_text(encoding="utf-8")
    assert _pin("--manifest", str(manifest), "--root", str(root), "--check").returncode == 0


@pytest.mark.req("G-08", "FP-30")
def test_pin_script_refuses_a_manifest_that_does_not_cover_every_pinned_image(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    before = (root / "infrastructure/compose/compose.release.yaml").read_bytes()
    manifest = _manifest(tmp_path, "7.8.9", _product_images() - {"fault-proxy"})
    proc = _pin("--manifest", str(manifest), "--root", str(root))
    assert proc.returncode == 1 and "fault-proxy" in proc.stderr
    assert (root / "infrastructure/compose/compose.release.yaml").read_bytes() == before


@pytest.mark.req("G-08", "FP-30")
def test_repository_release_compose_matches_the_pinned_release_manifest_format(tmp_path: Path) -> None:
    """The committed pins round-trip through the script: a manifest built from them changes nothing."""
    pin_module = _module(PIN_SCRIPT, "_bc_pin_release_compose")
    pins = pin_module.pins(RELEASE.read_text(encoding="utf-8"))
    (version,) = {v for v, _ in pins.values()}
    manifest = tmp_path / "release-manifest.json"
    images = [{"name": n, "digest": d} for n, (_, d) in pins.items()]
    manifest.write_text(json.dumps({"version": version, "images": images}), encoding="utf-8")
    proc = _pin("--manifest", str(manifest), "--root", str(REPO_ROOT), "--check")
    assert proc.returncode == 0, proc.stderr
