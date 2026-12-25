# SPDX-License-Identifier: Apache-2.0
"""GA release pipeline contracts (Master stage 29, §17; FP-30, G-08, NFR-26, TH-10, TH-04).

`release.yml` builds every shippable artefact (Python distributions, the npm SDK and the capture
extension, the Rust engine per supported host, the product OCI images and the Helm chart), writes an
SBOM per image and per package, a flat release directory with `SHA256SUMS` and a manifest, signs and
attests keylessly with cosign on a tag (or on an explicit rehearsal), verifies everything in a separate
job without an OIDC token and publishes only from a tag through the maintainer-approved `release`
environment. The helper scripts are exercised here with synthetic inputs; nothing is published.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
DIGEST = "sha256:" + "a" * 64
CHART_DIGEST = "sha256:" + "b" * 64

LoadYaml = Callable[[Path], Any]


def _module(monkeypatch: pytest.MonkeyPatch, name: str) -> Iterator[ModuleType]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts" / "dev"))
    module = importlib.import_module(name)
    yield module
    for loaded in (name, "devlib", "release_dry_run", "build_images", "release_verify"):
        sys.modules.pop(loaded, None)


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    yield from _module(monkeypatch, "release_pipeline")


@pytest.fixture
def verify(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    yield from _module(monkeypatch, "release_verify")


@pytest.fixture
def images(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    yield from _module(monkeypatch, "build_images")


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _ref(object_type: str, sha: str) -> dict[str, Any]:
    return {"ref": "refs/tags/v1.0.0", "object": {"type": object_type, "sha": sha}}


def _tag(*, verified: bool = True, reason: str = "valid", target: str = SHA, name: str = "v1.0.0") -> dict[str, Any]:
    return {
        "tag": name,
        "object": {"type": "commit", "sha": target},
        "verification": {"verified": verified, "reason": reason},
    }


# ----------------------------------------------------------------------------- version and tag


@pytest.mark.req("FP-30", "TH-10")
def test_release_version_comes_from_the_tag_or_the_input(pipeline: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"version": "0.9.0"}', encoding="utf-8")
    assert pipeline.resolve_version(tmp_path, ref_type="tag", ref_name="v1.0.0", requested="") == "1.0.0"
    assert (
        pipeline.resolve_version(tmp_path, ref_type="branch", ref_name="main", requested="1.0.0-rc.1") == "1.0.0-rc.1"
    )
    assert pipeline.resolve_version(tmp_path, ref_type="branch", ref_name="main", requested="") == "0.9.0"
    for bad_tag in ("1.0.0", "v1.0", "vlatest"):
        with pytest.raises(ValueError):
            pipeline.resolve_version(tmp_path, ref_type="tag", ref_name=bad_tag, requested="")
    with pytest.raises(ValueError):
        pipeline.resolve_version(tmp_path, ref_type="tag", ref_name="v1.0.0", requested="1.0.1")


@pytest.mark.req("FP-30", "TH-10")
def test_tag_check_accepts_only_a_signed_annotated_tag_on_the_built_commit(pipeline: ModuleType) -> None:
    assert pipeline.evaluate_tag("v1.0.0", _ref("tag", "t" * 40), _tag(), SHA) == []
    assert any("annotated" in e for e in pipeline.evaluate_tag("v1.0.0", _ref("commit", SHA), None, SHA))
    assert any("signature" in e for e in pipeline.evaluate_tag("v1.0.0", _ref("tag", "t"), _tag(verified=False), SHA))
    unverified = pipeline.evaluate_tag("v1.0.0", _ref("tag", "t"), _tag(reason="unknown_key"), SHA)
    assert any("unknown_key" in e for e in unverified)
    moved = pipeline.evaluate_tag("v1.0.0", _ref("tag", "t"), _tag(target=OTHER_SHA), SHA)
    assert any("points to" in e for e in moved)
    assert any("name" in e for e in pipeline.evaluate_tag("v1.0.0", _ref("tag", "t"), _tag(name="v1.0.1"), SHA))


@pytest.mark.req("FP-30", "TH-10")
def test_rehearsal_checks_a_github_verified_commit_signature(pipeline: ModuleType) -> None:
    good = {"sha": SHA, "commit": {"verification": {"verified": True, "reason": "valid"}}}
    assert pipeline.evaluate_commit(good, SHA) == []
    bad = {"sha": SHA, "commit": {"verification": {"verified": False, "reason": "unsigned"}}}
    assert any("unsigned" in e for e in pipeline.evaluate_commit(bad, SHA))
    assert pipeline.evaluate_commit(good, OTHER_SHA), "a different commit is refused"


# ----------------------------------------------------------------------------- provenance


@pytest.mark.req("FP-30", "TH-10")
def test_provenance_predicate_is_slsa_v1_and_names_the_source(pipeline: ModuleType) -> None:
    env = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "example/bugclone",
        "GITHUB_WORKFLOW_REF": "example/bugclone/.github/workflows/release.yml@refs/tags/v1.0.0",
        "GITHUB_REF": "refs/tags/v1.0.0",
        "GITHUB_SHA": SHA,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_RUN_ID": "42",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_ENVIRONMENT": "github-hosted",
    }
    predicate = pipeline.provenance_predicate(env)
    definition = predicate["buildDefinition"]
    assert definition["buildType"].startswith("https://actions.github.io/buildtypes/workflow/v1")
    assert definition["externalParameters"]["workflow"] == {
        "ref": "refs/tags/v1.0.0",
        "repository": "https://github.com/example/bugclone",
        "path": ".github/workflows/release.yml",
    }
    (source,) = definition["resolvedDependencies"]
    assert source["uri"] == "git+https://github.com/example/bugclone@refs/tags/v1.0.0"
    assert source["digest"] == {"gitCommit": SHA}
    details = predicate["runDetails"]
    assert details["builder"]["id"].endswith(".github/workflows/release.yml@refs/tags/v1.0.0")
    assert details["metadata"]["invocationId"] == "https://github.com/example/bugclone/actions/runs/42/attempts/1"
    with pytest.raises(ValueError):
        pipeline.provenance_predicate({k: v for k, v in env.items() if k != "GITHUB_SHA"})


# ----------------------------------------------------------------------------- assemble


def _inputs(tmp_path: Path) -> list[Path]:
    python = tmp_path / "in" / "python"
    _write(python / "bugclone_domain-1.0.0-py3-none-any.whl", b"wheel")
    _write(python / "bugclone_domain-1.0.0.tar.gz", b"sdist")
    _write(python / "bugclone_domain-1.0.0.cdx.json", b"{}")
    chart = tmp_path / "in" / "chart"
    _write(chart / "bugclone-1.0.0.tgz", b"chart")
    return [python, chart]


def _assemble(pipeline: ModuleType, tmp_path: Path, *, signed: bool) -> tuple[Path, dict[str, Any]]:
    out = tmp_path / "release"
    manifest = pipeline.assemble(
        version="1.0.0",
        inputs=_inputs(tmp_path),
        out=out,
        images=[{"name": "api", "repository": "bugclone/api", "digest": DIGEST}],
        chart={"name": "bugclone", "repository": "charts/bugclone", "version": "1.0.0", "digest": CHART_DIGEST},
        repository="example/bugclone",
        git_sha=SHA,
        ref="refs/tags/v1.0.0",
        signed=signed,
    )
    return out, manifest


@pytest.mark.req("FP-30", "NFR-26", "TH-10")
def test_assemble_writes_a_flat_release_with_checksums_and_manifest(pipeline: ModuleType, tmp_path: Path) -> None:
    out, manifest = _assemble(pipeline, tmp_path, signed=True)
    names = sorted(p.name for p in out.iterdir())
    assert "SHA256SUMS" in names and "release-manifest.json" in names and "verify-release.py" in names
    lines = (out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    listed = [line.split("  ", 1)[1] for line in lines]
    assert listed == sorted(listed), "deterministic order"
    assert "SHA256SUMS" not in listed
    for line in lines:
        digest, name = line.split("  ", 1)
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
    assert set(listed) == set(names) - {"SHA256SUMS"}
    on_disk = json.loads((out / "release-manifest.json").read_text(encoding="utf-8"))
    assert on_disk == manifest
    assert manifest["schema"] == "bugclone.release-manifest.v1"
    assert manifest["images"][0]["digest"] == DIGEST and manifest["chart"]["digest"] == CHART_DIGEST
    assert manifest["signed"] is True and manifest["git_sha"] == SHA
    assert {a["name"] for a in manifest["assets"]} == set(listed) - {"release-manifest.json"}


@pytest.mark.req("FP-30", "TH-10")
def test_assemble_refuses_duplicates_bad_digests_and_floating_versions(pipeline: ModuleType, tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    _write(tmp_path / "in" / "dup" / "bugclone-1.0.0.tgz", b"other")
    common: dict[str, Any] = {
        "out": tmp_path / "release",
        "chart": None,
        "repository": "example/bugclone",
        "git_sha": SHA,
        "ref": "refs/heads/main",
        "signed": False,
    }
    with pytest.raises(ValueError, match="duplicate"):
        pipeline.assemble(version="1.0.0", inputs=[*inputs, tmp_path / "in" / "dup"], images=[], **common)
    with pytest.raises(ValueError, match="digest"):
        bad = [{"name": "api", "repository": "bugclone/api", "digest": "latest"}]
        pipeline.assemble(version="1.0.0", inputs=inputs, images=bad, **common)
    with pytest.raises(ValueError, match="version"):
        pipeline.assemble(version="latest", inputs=inputs, images=[], **common)


# ----------------------------------------------------------------------------- verify (user-facing)


@pytest.mark.req("FP-30", "TH-10")
def test_verify_script_uses_only_the_standard_library() -> None:
    tree = ast.parse((REPO_ROOT / "scripts" / "dev" / "release_verify.py").read_text(encoding="utf-8"))
    modules = {a.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
    modules |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert modules <= set(sys.stdlib_module_names) | {"__future__"}, modules


@pytest.mark.req("FP-30", "TH-10")
def test_verify_checksums_detects_tampering_missing_and_unlisted_files(
    pipeline: ModuleType, verify: ModuleType, tmp_path: Path
) -> None:
    out, _ = _assemble(pipeline, tmp_path, signed=False)
    assert verify.verify_checksums(out) == []
    (out / "bugclone-1.0.0.tgz").write_bytes(b"tampered")
    assert any("bugclone-1.0.0.tgz" in p and "mismatch" in p for p in verify.verify_checksums(out))
    (out / "bugclone-1.0.0.tgz").unlink()
    assert any("missing" in p for p in verify.verify_checksums(out))
    _write(out / "bugclone-1.0.0.tgz", b"chart")
    _write(out / "extra.bin", b"x")
    assert any("extra.bin" in p and "not listed" in p for p in verify.verify_checksums(out))
    (out / "extra.bin").unlink()
    _write(out / "extra.bin.sigstore.json", b"{}")
    assert any("extra.bin.sigstore.json" in p for p in verify.verify_checksums(out)), "only listed assets are signed"


@pytest.mark.req("FP-30", "TH-10")
@pytest.mark.parametrize(
    "line",
    [
        "zz  file",
        "a" * 64 + " file",
        "a" * 64 + "  ../escape",
        "a" * 64 + "  /abs",
        "a" * 64 + "  dir/file",
        "a" * 64 + "  C:file",
    ],
)
def test_verify_rejects_malformed_or_unsafe_checksum_lines(verify: ModuleType, line: str) -> None:
    with pytest.raises(ValueError):
        verify.parse_sums(line + "\n")


@pytest.mark.req("FP-30", "TH-10", "TH-04")
def test_verify_builds_keyless_cosign_checks_for_blobs_images_and_chart(
    pipeline: ModuleType, verify: ModuleType, tmp_path: Path
) -> None:
    out, manifest = _assemble(pipeline, tmp_path, signed=True)
    identity = verify.certificate_identity("example/bugclone", "refs/tags/v1.0.0")
    assert identity == "https://github.com/example/bugclone/.github/workflows/release.yml@refs/tags/v1.0.0"
    commands = verify.cosign_commands(manifest, out, identity, registry="localhost:5000", cosign="cosign")
    flat = [" ".join(c) for c in commands]
    assert all("--key" not in c for c in flat), "keyless only"
    assert all(f"--certificate-identity {identity}" in c for c in flat)
    assert all("--certificate-oidc-issuer https://token.actions.githubusercontent.com" in c for c in flat)
    assert any(c.startswith("cosign verify-blob ") and c.endswith(" " + str(out / "SHA256SUMS")) for c in flat)
    assert any("verify-blob-attestation" in c and "--type slsaprovenance1" in c for c in flat)
    for asset in manifest["assets"]:
        assert any(f"--bundle {out / (asset['name'] + '.sigstore.json')}" in c for c in flat), asset["name"]
    image = f"localhost:5000/bugclone/api@{DIGEST}"
    assert any(c.startswith("cosign verify ") and c.endswith(image) for c in flat)
    for kind in ("spdxjson", "cyclonedx", "slsaprovenance1"):
        assert any("verify-attestation" in c and f"--type {kind}" in c and c.endswith(image) for c in flat), kind
    assert any(c.endswith(f"localhost:5000/charts/bugclone@{CHART_DIGEST}") for c in flat)


@pytest.mark.req("FP-30", "TH-10")
def test_verify_is_blocked_without_cosign_and_refuses_an_unsigned_release(
    pipeline: ModuleType, verify: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed, _ = _assemble(pipeline, tmp_path / "s", signed=True)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    args = ["--dir", str(signed), "--repo", "example/bugclone", "--tag", "v1.0.0"]
    assert verify.main(args) == 2, "missing cosign is BLOCKED, never a silent pass"
    assert verify.main([*args, "--checksums-only"]) == 0
    unsigned, _ = _assemble(pipeline, tmp_path / "u", signed=False)
    base = ["--dir", str(unsigned), "--repo", "example/bugclone", "--tag", "v1.0.0"]
    assert verify.main(base) == 1, "an unsigned release does not pass a signature check"
    assert verify.main([*base, "--checksums-only"]) == 0


# ----------------------------------------------------------------------------- publish plan


def _fake_bundles(out: Path) -> None:
    """Placeholder bundle files: the plan only checks that every signature is present."""
    for path in list(out.iterdir()):
        _write(out / (path.name + ".sigstore.json"), b"{}")
    _write(out / "SHA256SUMS.provenance.sigstore.json", b"{}")


@pytest.mark.req("FP-30", "TH-10", "TH-04")
def test_publish_plan_copies_signed_digests_and_drafts_the_release(pipeline: ModuleType, tmp_path: Path) -> None:
    out, manifest = _assemble(pipeline, tmp_path, signed=True)
    with pytest.raises(ValueError, match="bundle"):
        pipeline.publish_plan(
            manifest, out, repository="example/bugclone", tag="v1.0.0", source="s", target="t", pypi=False, npm=False
        )
    _fake_bundles(out)
    common: dict[str, Any] = {
        "repository": "example/bugclone",
        "tag": "v1.0.0",
        "source": "localhost:5000",
        "target": "ghcr.io/example",
    }
    plan = pipeline.publish_plan(manifest, out, pypi=False, npm=False, **common)
    flat = [" ".join(c) for c in plan]
    # oras cp -r copies the referrers too: cosign v3 stores signatures and attestations as OCI referrers,
    # which the deprecated cosign copy left behind (the v1.0.0 publish found no signatures in GHCR).
    copy = "oras cp -r --from-plain-http"
    assert f"{copy} localhost:5000/bugclone/api@{DIGEST} ghcr.io/example/bugclone/api:1.0.0" in flat
    assert f"{copy} localhost:5000/charts/bugclone@{CHART_DIGEST} ghcr.io/example/charts/bugclone:1.0.0" in flat
    assert not any(c[:2] == ["cosign", "copy"] for c in plan)
    assert any("release_verify.py" in c and "--registry ghcr.io/example" in c for c in flat)
    (release,) = [c for c in plan if c[:3] == ["gh", "release", "create"]]
    assert "--draft" in release and "--verify-tag" in release and "v1.0.0" in release
    assert str(out / "SHA256SUMS") in release and str(out / "SHA256SUMS.sigstore.json") in release
    assert not any(c[0] in ("uv", "npm") for c in plan), "PyPI and npm only when enabled"
    assert all(":latest" not in c for c in flat)
    enabled = pipeline.publish_plan(manifest, out, pypi=True, npm=True, **common)
    assert any(c[:2] == ["uv", "publish"] and "--trusted-publishing" in c for c in enabled)
    assert not any(c[:2] == ["npm", "publish"] for c in enabled), "no npm package in this synthetic release"


@pytest.mark.req("FP-30", "TH-10")
def test_publish_refuses_unsigned_releases_and_non_tag_refs(pipeline: ModuleType, tmp_path: Path) -> None:
    unsigned, manifest = _assemble(pipeline, tmp_path / "u", signed=False)
    with pytest.raises(ValueError, match="signed"):
        pipeline.publish_plan(
            manifest,
            unsigned,
            repository="example/bugclone",
            tag="v1.0.0",
            source="localhost:5000",
            target="ghcr.io/example",
            pypi=False,
            npm=False,
        )
    signed, _ = _assemble(pipeline, tmp_path / "s", signed=True)
    _fake_bundles(signed)
    base = ["publish", "--dir", str(signed), "--repository", "example/bugclone", "--tag", "v1.0.0"]
    base += ["--source", "localhost:5000", "--target", "ghcr.io/example"]
    assert pipeline.main(base) == 0, "the plan is printed, nothing runs"
    env = {"GITHUB_REF": "refs/heads/main", "GITHUB_REF_TYPE": "branch"}
    assert pipeline.main([*base, "--execute"], environ=env) == 1, "publishing runs only from the tag"


@pytest.mark.req("FP-30", "TH-10")
def test_publish_executes_with_paths_that_resolve_from_the_release_directory(
    pipeline: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tag build passes a relative --dir and every command runs with cwd=release dir (v1.0.0 regression)."""
    work = tmp_path / "work"
    signed, _ = _assemble(pipeline, work, signed=True)
    _fake_bundles(signed)
    monkeypatch.chdir(work)
    relative = signed.relative_to(work).as_posix()
    calls: list[tuple[list[str], Path]] = []

    def fake_run(argv: list[str], cwd: Path | None = None, **_: Any) -> int:
        calls.append((list(argv), Path(cwd) if cwd is not None else Path.cwd()))
        return 0

    monkeypatch.setattr(pipeline.devlib, "run", fake_run)
    argv = ["publish", "--dir", relative, "--repository", "example/bugclone", "--tag", "v1.0.0"]
    argv += ["--source", "localhost:5000", "--target", "ghcr.io/example", "--execute"]
    env = {"GITHUB_REF": "refs/tags/v1.0.0", "GITHUB_REF_TYPE": "tag"}
    assert pipeline.main(argv, environ=env) == 0
    (verify,) = [(c, cwd) for c, cwd in calls if any("release_verify.py" in part for part in c)]
    command, cwd = verify
    directory = Path(command[command.index("--dir") + 1])
    assert ((cwd / directory) / "SHA256SUMS").is_file(), "release_verify.py must find SHA256SUMS"
    (release,) = [(c, cwd) for c, cwd in calls if c[:3] == ["gh", "release", "create"]]
    command, cwd = release
    assets = [Path(part) for part in command if part.endswith(("SHA256SUMS", ".sigstore.json"))]
    assert assets and all((cwd / asset).is_file() for asset in assets), "release assets must resolve"


# ----------------------------------------------------------------------------- python packages


@pytest.mark.req("FP-30", "G-08")
def test_api_sdist_builds_a_wheel_with_the_migrations(tmp_path: Path) -> None:
    """The release builds wheels from sdists: the API sdist must carry the root migrations/ directory."""
    import shutil
    import subprocess
    import tarfile
    import zipfile

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not installed")
    out = tmp_path / "dist"

    def build(*args: str) -> None:
        proc = subprocess.run([uv, "build", *args, "--out-dir", str(out)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr[-2000:]

    build("--sdist", str(REPO_ROOT / "apps" / "api"))
    (sdist,) = out.glob("bugclone_api-*.tar.gz")
    with tarfile.open(sdist) as archive:
        assert any(name.endswith("/migrations/env.py") for name in archive.getnames())
    build("--wheel", str(sdist))
    (wheel,) = out.glob("bugclone_api-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        assert "bugclone_api/_migrations/env.py" in archive.namelist()


# ----------------------------------------------------------------------------- images


@pytest.mark.req("FP-30", "TH-10")
def test_build_images_lists_the_matrix_and_writes_oci_archives(
    images: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert images.main(["--list-json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    names = {entry["name"] for entry in listed}
    assert {"runner", "browser-runner", "api", "worker", "web", "mcp"} <= names
    assert all((REPO_ROOT / entry["dockerfile"]).is_file() for entry in listed)
    spec = next(i for i in images.IMAGES if i.name == "browser-runner")
    label = "org.opencontainers.image.version=1.0.0"
    argv = images.build_command("docker", spec, REPO_ROOT, "1.0.0", oci_dir=Path("out"), labels=[label])
    assert argv[:3] == ["docker", "buildx", "build"]
    assert "--provenance=false" in argv and "--sbom=false" in argv
    assert f"type=oci,dest={Path('out') / 'browser-runner.oci.tar'}" in argv
    assert argv[argv.index("--target") + 1] == "runtime"
    assert label in argv
    assert images.main(["--tag", "latest", "--dry-run"]) != 0


# ----------------------------------------------------------------------------- workflow


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps", []))


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


def _uses(job: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    return [step for step in _steps(job) if str(step.get("uses", "")).startswith(prefix)]


@pytest.mark.req("FP-30", "G-08", "NFR-26", "TH-10")
def test_release_workflow_builds_every_artefact_with_sboms(load_yaml: LoadYaml) -> None:
    workflow = load_yaml(WORKFLOW)
    triggers = workflow.get(True, workflow.get("on"))
    assert triggers["push"] == {"tags": ["v*"]}
    assert workflow["permissions"] == {"contents": "read"}
    dispatch = triggers["workflow_dispatch"]["inputs"]
    assert dispatch["sign"]["default"] is False, "a plain dry run never signs"
    jobs = workflow["jobs"]
    pre = _runs(jobs["preconditions"])
    assert "release_dry_run.py" in pre and "check_traceability.py --release" in pre
    assert "release_pipeline.py tag-check" in pre
    gate = next(s for s in _steps(jobs["preconditions"]) if "check_traceability.py --release" in str(s.get("run")))
    assert 'if [ "$REF_TYPE" = "tag" ]; then exit 1; fi' in gate["run"], "the spec release gate blocks a tag build"
    assert "uv build --all-packages" in _runs(jobs["python"])
    assert "--format cyclonedx1.5" in _runs(jobs["python"])
    npm = _runs(jobs["npm"])
    assert "pnpm --filter @bugclone/sdk pack" in npm and "capture-extension" in npm
    engine = jobs["engine"]
    targets = {entry["target"] for entry in engine["strategy"]["matrix"]["include"]}
    assert targets == {"x86_64-unknown-linux-gnu", "aarch64-apple-darwin", "x86_64-pc-windows-msvc"}
    assert "cargo build" in _runs(engine) and "--locked" in _runs(engine)
    image = jobs["images"]
    assert "fromJSON" in str(image["strategy"]["matrix"])
    assert "build_images.py" in _runs(image) and "--oci-dir" in _runs(image)
    assert "spdx-json" in _runs(image) and "cyclonedx-json" in _runs(image)
    chart = _runs(jobs["chart"])
    assert "helm lint" in chart and "helm package" in chart
    text = WORKFLOW.read_text(encoding="utf-8")
    pinned = re.compile(r"^[a-z0-9./-]+:v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
    for var in ("SYFT_IMAGE", "REGISTRY_IMAGE"):
        found = re.search(var + r':\s*"?([^\s"]+)', text)
        assert found and pinned.match(found.group(1)), var


@pytest.mark.req("FP-30", "NFR-26", "TH-10", "TH-04")
def test_release_workflow_signs_keyless_and_verifies_without_oidc(load_yaml: LoadYaml) -> None:
    jobs = load_yaml(WORKFLOW)["jobs"]
    sign = jobs["sign"]
    assert sign["permissions"] == {"contents": "read", "id-token": "write"}
    runs = _runs(sign)
    assert "release_pipeline.py assemble" in runs and "release_pipeline.py provenance" in runs
    for command in ("cosign sign ", "cosign attest ", "cosign sign-blob", "cosign attest-blob", "helm push"):
        assert command in runs, command
    for kind in ("spdxjson", "cyclonedx", "slsaprovenance1"):
        assert f"--type {kind}" in runs, kind
    assert "--key" not in runs, "keyless signing (Fulcio/Rekor), no long-lived key"
    (installer,) = _uses(sign, "sigstore/cosign-installer@")
    assert re.fullmatch(r"v\d+\.\d+\.\d+", str(installer["with"]["cosign-release"]))
    verify = jobs["verify"]
    assert "sign" in verify["needs"]
    assert "id-token" not in (verify.get("permissions") or {})
    assert "verify-release.py" in _runs(verify), "the job runs the copy shipped in the release"
    for name, job in jobs.items():
        if name not in ("sign", "publish"):
            assert "id-token" not in (job.get("permissions") or {}), name


@pytest.mark.req("FP-30", "TH-10", "TH-04")
def test_release_workflow_publishes_only_from_a_tag_after_maintainer_approval(load_yaml: LoadYaml) -> None:
    jobs = load_yaml(WORKFLOW)["jobs"]
    publish = jobs["publish"]
    assert publish["environment"] == "release", "required reviewers on the environment are the final approval"
    assert "github.ref_type == 'tag'" in publish["if"] and "github.event_name == 'push'" in publish["if"]
    assert "verify" in publish["needs"]
    assert set(publish["permissions"]) == {"contents", "packages", "id-token"}
    assert "release_pipeline.py publish" in _runs(publish) and "--execute" in _runs(publish)
    assert any(str(step.get("uses", "")).startswith("oras-project/setup-oras@") for step in publish["steps"]), (
        "publish copies images with their referrers (signatures, attestations) through oras"
    )
    plan = jobs["publish-plan"]
    assert "github.ref_type != 'tag'" in plan["if"]
    assert "release_pipeline.py publish" in _runs(plan) and "--execute" not in _runs(plan)
    assert not plan.get("permissions") or plan["permissions"] == {"contents": "read"}
    text = WORKFLOW.read_text(encoding="utf-8")
    for forbidden in ("docker push", "git push", "gh release", "npm publish", "uv publish", "twine"):
        assert forbidden not in text, f"publishing goes through release_pipeline.py, not {forbidden}"
