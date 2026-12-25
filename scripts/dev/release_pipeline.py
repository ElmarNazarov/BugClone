# SPDX-License-Identifier: Apache-2.0
"""GA release pipeline helpers (Master stage 29, §17; FP-30, G-08, NFR-26, TH-10).

Usage::

    uv run python scripts/dev/release_pipeline.py version [--ref-type T --ref-name N] [--requested X.Y.Z]
    uv run python scripts/dev/release_pipeline.py tag-check --repository OWNER/NAME (--tag vX.Y.Z | --commit SHA)
                                                           --sha SHA
    uv run python scripts/dev/release_pipeline.py provenance --out FILE
    uv run python scripts/dev/release_pipeline.py assemble --version X.Y.Z --out DIR --input DIR ...
                                                          [--images FILE] [--chart FILE] [--signed]
    uv run python scripts/dev/release_pipeline.py publish --dir DIR --repository OWNER/NAME --tag vX.Y.Z
                                                         --source REGISTRY --target REGISTRY
                                                         [--pypi] [--npm] [--execute]

* `version` prints the release version: the tag without its `v` on a tag build, otherwise the requested
  version or the root `package.json` version. A tag and a different requested version are refused.
* `tag-check` asks the GitHub API (`gh api`) whether the release tag is an annotated tag whose signature
  GitHub verified against the tagger's registered GPG/SSH key and that points at the commit being built.
  `--commit` checks a commit signature instead; the rehearsal uses it because no release tag exists yet.
* `provenance` writes a SLSA v1 provenance predicate for the current GitHub Actions run; cosign signs it
  (`cosign attest --type slsaprovenance1`).
* `assemble` copies the build outputs into one flat release directory, adds the user-facing verification
  script and writes `release-manifest.json` and `SHA256SUMS`.
* `publish` prints the publishing plan (default) or runs it (`--execute`, only on the tag build): copy the
  signed image and chart digests with their signatures to the target registry, verify them there and
  create a *draft* GitHub release with every asset. PyPI (trusted publishing) and npm are opt-in.

External tools run as argv lists; nothing goes through a shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import devlib

MANIFEST_SCHEMA = "bugclone.release-manifest.v1"
MANIFEST = "release-manifest.json"
SUMS = "SHA256SUMS"
VERIFY_SCRIPT = "verify-release.py"
BUNDLE_SUFFIX = ".sigstore.json"
WORKFLOW_PATH = ".github/workflows/release.yml"
BUILD_TYPE = "https://actions.github.io/buildtypes/workflow/v1"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*$")
_GH_TIMEOUT = 60


# ----------------------------------------------------------------------------- version


def resolve_version(root: Path, *, ref_type: str, ref_name: str, requested: str) -> str:
    """Release version for this build; ValueError when the inputs disagree or are not semver."""
    if ref_type == "tag":
        if not ref_name.startswith("v") or not _SEMVER_RE.match(ref_name[1:]):
            raise ValueError(f"release tag {ref_name!r} is not v<semver>")
        version = ref_name[1:]
        if requested and requested != version:
            raise ValueError(f"requested version {requested} differs from the tag {ref_name}")
        return version
    version = requested or _package_version(root)
    if not _SEMVER_RE.match(version):
        raise ValueError(f"release version {version!r} is not a semantic version")
    return version


def _package_version(root: Path) -> str:
    path = root / "package.json"
    if path.is_file():
        value = json.loads(path.read_text(encoding="utf-8")).get("version")
        if isinstance(value, str):
            return value
    return ""


# ----------------------------------------------------------------------------- tag signature


def _verification(obj: Mapping[str, Any] | None) -> tuple[bool, str]:
    verification = (obj or {}).get("verification") or {}
    return bool(verification.get("verified")), str(verification.get("reason", "missing"))


def evaluate_tag(
    tag: str, ref: Mapping[str, Any], tag_object: Mapping[str, Any] | None, expected_sha: str
) -> list[str]:
    """Problems with the release tag (empty when it is a GitHub-verified signed annotated tag on the commit)."""
    target = ref.get("object") or {}
    if target.get("type") != "tag" or tag_object is None:
        return [f"{tag} is not an annotated tag; create it with 'git tag -s' (a signed annotated tag)"]
    errors: list[str] = []
    if tag_object.get("tag") != tag:
        errors.append(f"tag object name {tag_object.get('tag')!r} does not match {tag}")
    verified, reason = _verification(tag_object)
    if not verified or reason != "valid":
        errors.append(f"{tag}: GitHub did not verify the tag signature (reason: {reason})")
    pointed = (tag_object.get("object") or {}).get("sha")
    if pointed != expected_sha:
        errors.append(f"{tag} points to {pointed}, not to the built commit {expected_sha}")
    return errors


def evaluate_commit(commit: Mapping[str, Any], expected_sha: str) -> list[str]:
    """Problems with a commit signature as reported by the GitHub commits API."""
    errors: list[str] = []
    if commit.get("sha") != expected_sha:
        errors.append(f"API returned commit {commit.get('sha')}, expected {expected_sha}")
    verified, reason = _verification(commit.get("commit"))
    if not verified or reason != "valid":
        errors.append(f"commit {expected_sha}: signature not verified by GitHub (reason: {reason})")
    return errors


def _gh_json(gh: str, path: str) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            [gh, "api", path], capture_output=True, text=True, encoding="utf-8", timeout=_GH_TIMEOUT, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"gh api {path} failed to run: {type(exc).__name__}") from exc
    if completed.returncode != 0:
        tail = " | ".join(completed.stderr.strip().splitlines()[-3:])
        raise RuntimeError(f"gh api {path} exited with {completed.returncode}: {tail}")
    data = json.loads(completed.stdout)
    if not isinstance(data, dict):
        raise RuntimeError(f"gh api {path}: unexpected response")
    return data


def tag_check(repository: str, sha: str, *, tag: str | None, commit: str | None) -> int:
    if not _REPO_RE.match(repository) or not _SHA_RE.match(sha):
        print("ERROR: --repository must be OWNER/NAME and --sha a full commit SHA", file=sys.stderr)
        return devlib.EXIT_FAILED
    gh = devlib.find_tool("gh")
    if gh is None:
        return devlib.report(devlib.Outcome(devlib.EXIT_BLOCKED, "BLOCKED: gh CLI not found; install GitHub CLI."))
    try:
        if tag is not None:
            if not re.fullmatch(r"v[0-9A-Za-z.+-]+", tag):
                print(f"ERROR: invalid tag {tag!r}", file=sys.stderr)
                return devlib.EXIT_FAILED
            ref = _gh_json(gh, f"repos/{repository}/git/ref/tags/{tag}")
            obj = ref.get("object") or {}
            tag_object = (
                _gh_json(gh, f"repos/{repository}/git/tags/{obj.get('sha')}") if obj.get("type") == "tag" else None
            )
            errors = evaluate_tag(tag, ref, tag_object, sha)
            subject = f"tag {tag}"
        else:
            assert commit is not None
            errors = evaluate_commit(_gh_json(gh, f"repos/{repository}/commits/{commit}"), sha)
            subject = f"commit {commit} (rehearsal: no release tag exists)"
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return devlib.EXIT_FAILED
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        return devlib.EXIT_FAILED
    print(f"OK: {subject} carries a signature GitHub verified (reason: valid) and points at {sha}")
    return devlib.EXIT_OK


# ----------------------------------------------------------------------------- provenance


def provenance_predicate(env: Mapping[str, str]) -> dict[str, Any]:
    """SLSA v1 provenance predicate (https://slsa.dev/provenance/v1) for this GitHub Actions run."""
    required = (
        "GITHUB_SERVER_URL",
        "GITHUB_REPOSITORY",
        "GITHUB_WORKFLOW_REF",
        "GITHUB_REF",
        "GITHUB_SHA",
        "GITHUB_EVENT_NAME",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
    )
    missing = [name for name in required if not env.get(name)]
    if missing:
        raise ValueError(f"missing GitHub Actions environment: {', '.join(missing)}")
    server, repository, ref = env["GITHUB_SERVER_URL"], env["GITHUB_REPOSITORY"], env["GITHUB_REF"]
    repo_url = f"{server}/{repository}"
    workflow_ref = env["GITHUB_WORKFLOW_REF"]
    path = workflow_ref.split("@", 1)[0].removeprefix(f"{repository}/")
    return {
        "buildDefinition": {
            "buildType": BUILD_TYPE,
            "externalParameters": {"workflow": {"ref": ref, "repository": repo_url, "path": path}},
            "internalParameters": {
                "github": {
                    "event_name": env["GITHUB_EVENT_NAME"],
                    "repository_id": env.get("GITHUB_REPOSITORY_ID", ""),
                    "repository_owner_id": env.get("GITHUB_REPOSITORY_OWNER_ID", ""),
                    "runner_environment": env.get("RUNNER_ENVIRONMENT", ""),
                }
            },
            "resolvedDependencies": [{"uri": f"git+{repo_url}@{ref}", "digest": {"gitCommit": env["GITHUB_SHA"]}}],
        },
        "runDetails": {
            "builder": {"id": f"{server}/{workflow_ref}"},
            "metadata": {
                "invocationId": f"{repo_url}/actions/runs/{env['GITHUB_RUN_ID']}/attempts/{env['GITHUB_RUN_ATTEMPT']}"
            },
        },
    }


# ----------------------------------------------------------------------------- assemble


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_reference(kind: str, entry: Mapping[str, Any]) -> None:
    if not _DIGEST_RE.match(str(entry.get("digest", ""))):
        raise ValueError(f"{kind} {entry.get('name')!r}: digest must be sha256:<64 hex>")
    if not re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", str(entry.get("repository", ""))):
        raise ValueError(f"{kind} {entry.get('name')!r}: invalid repository {entry.get('repository')!r}")


def assemble(
    *,
    version: str,
    inputs: Sequence[Path],
    out: Path,
    images: Sequence[Mapping[str, Any]],
    chart: Mapping[str, Any] | None,
    repository: str,
    git_sha: str,
    ref: str,
    signed: bool,
) -> dict[str, Any]:
    """Flat release directory with `release-manifest.json` and `SHA256SUMS`; returns the manifest."""
    if not _SEMVER_RE.match(version):
        raise ValueError(f"release version {version!r} is not a semantic version")
    for image in images:
        _check_reference("image", image)
    if chart is not None:
        _check_reference("chart", chart)
    sources: dict[str, Path] = {}
    for directory in inputs:
        for path in sorted(p for p in directory.rglob("*") if p.is_file()):
            if not _SAFE_NAME_RE.match(path.name) or path.name in (MANIFEST, SUMS, VERIFY_SCRIPT):
                raise ValueError(f"unexpected release file name {path.name!r} in {directory}")
            if path.name in sources:
                raise ValueError(f"duplicate release file name {path.name!r} ({sources[path.name]} and {path})")
            sources[path.name] = path
    out.mkdir(parents=True, exist_ok=True)
    for name, path in sources.items():
        shutil.copyfile(path, out / name)
    shutil.copyfile(Path(__file__).with_name("release_verify.py"), out / VERIFY_SCRIPT)
    assets = [
        {"name": name, "sha256": _sha256(out / name), "bytes": (out / name).stat().st_size}
        for name in sorted([*sources, VERIFY_SCRIPT])
    ]
    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "version": version,
        "repository": repository,
        "git_sha": git_sha,
        "ref": ref,
        "signed": signed,
        "assets": assets,
        "images": [dict(image) for image in sorted(images, key=lambda i: str(i["name"]))],
        "chart": dict(chart) if chart is not None else None,
    }
    (out / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    names = sorted([*sources, VERIFY_SCRIPT, MANIFEST])
    lines = [f"{_sha256(out / name)}  {name}" for name in names]
    (out / SUMS).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return manifest


# ----------------------------------------------------------------------------- publish


def publish_plan(
    manifest: Mapping[str, Any],
    release_dir: Path,
    *,
    repository: str,
    tag: str,
    source: str,
    target: str,
    pypi: bool,
    npm: bool,
) -> list[list[str]]:
    """Commands that publish a verified, signed release (nothing runs here)."""
    if not manifest.get("signed"):
        raise ValueError("only a signed release can be published")
    version = str(manifest["version"])
    if tag != f"v{version}":
        raise ValueError(f"tag {tag} does not match release version {version}")
    missing = [
        name
        for name in (SUMS, *(str(a["name"]) for a in manifest.get("assets", [])))
        if not (release_dir / f"{name}{BUNDLE_SUFFIX}").is_file()
    ]
    if not (release_dir / f"{SUMS}.provenance{BUNDLE_SUFFIX}").is_file():
        missing.append(f"{SUMS}.provenance")
    if missing:
        raise ValueError(f"signature bundle missing for: {', '.join(missing[:5])}")
    plan: list[list[str]] = []
    references = [*manifest.get("images", []), *([manifest["chart"]] if manifest.get("chart") else [])]
    for entry in references:
        _check_reference("artefact", entry)
        repo, digest = entry["repository"], entry["digest"]
        # cosign v3 stores signatures and attestations as OCI referrers; oras cp -r copies them with the image
        # (the deprecated cosign copy did not, so the published images carried no signatures).
        plan.append(
            ["oras", "cp", "-r", "--from-plain-http", f"{source}/{repo}@{digest}", f"{target}/{repo}:{version}"]
        )
    verify = Path(__file__).with_name("release_verify.py")
    verify_argv = [sys.executable, str(verify), "--dir", str(release_dir), "--repo", repository, "--tag", tag]
    plan.append([*verify_argv, "--registry", target])
    assets = sorted(p for p in release_dir.iterdir() if p.is_file())
    notes = (
        f"BugClone {version}. Verify the downloads with: python3 {VERIFY_SCRIPT} --dir . --repo {repository} "
        f"--tag {tag} (see docs/operations/release.md). Changes: CHANGELOG.md."
    )
    plan.append(
        ["gh", "release", "create", tag, "--repo", repository, "--verify-tag", "--draft"]
        + ["--title", f"BugClone {version}", "--notes", notes]
        + [str(p) for p in assets]
    )
    if pypi:
        dists = [
            str(p) for p in assets if p.name.endswith((".whl", ".tar.gz")) and not p.name.startswith("bugclone-engine")
        ]
        if dists:
            plan.append(["uv", "publish", "--trusted-publishing", "always", *dists])
    if npm:
        for package in (p for p in assets if re.fullmatch(r"bugclone-sdk-.+\.tgz", p.name)):
            plan.append(["npm", "publish", str(package), "--provenance", "--access", "public"])
    return plan


def publish(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    # Absolute: every command runs with cwd=release_dir, so a relative --dir would resolve twice.
    release_dir: Path = args.dir.resolve()
    manifest = json.loads((release_dir / MANIFEST).read_text(encoding="utf-8"))
    try:
        plan = publish_plan(
            manifest,
            release_dir,
            repository=args.repository,
            tag=args.tag,
            source=args.source,
            target=args.target,
            pypi=args.pypi,
            npm=args.npm,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return devlib.EXIT_FAILED
    if not args.execute:
        print("Publishing plan (nothing is run; --execute on the tag build runs it):")
        for argv in plan:
            print("PLAN $ " + " ".join(argv))
        return devlib.EXIT_OK
    if environ.get("GITHUB_REF_TYPE") != "tag" or environ.get("GITHUB_REF") != f"refs/tags/{args.tag}":
        print(f"ERROR: --execute runs only on the build of refs/tags/{args.tag}", file=sys.stderr)
        return devlib.EXIT_FAILED
    for argv in plan:
        code = devlib.run(argv, cwd=release_dir)
        if code != 0:
            print(f"ERROR: publishing stopped: {argv[0]} {argv[1]} exited with {code}", file=sys.stderr)
            return devlib.EXIT_FAILED
    print(f"OK: published {args.tag} (the GitHub release is a draft until the maintainer publishes it)")
    return devlib.EXIT_OK


# ----------------------------------------------------------------------------- CLI


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BugClone GA release pipeline helpers.")
    sub = parser.add_subparsers(dest="command", required=True)
    version = sub.add_parser("version", help="print the release version")
    version.add_argument("--root", type=Path, default=devlib.repo_root())
    version.add_argument("--ref-type", default="")
    version.add_argument("--ref-name", default="")
    version.add_argument("--requested", default="")
    check = sub.add_parser("tag-check", help="verify the release tag (or a commit) signature via the GitHub API")
    check.add_argument("--repository", required=True)
    check.add_argument("--sha", required=True, help="commit being built")
    target = check.add_mutually_exclusive_group(required=True)
    target.add_argument("--tag")
    target.add_argument("--commit")
    prov = sub.add_parser("provenance", help="write the SLSA v1 provenance predicate of this run")
    prov.add_argument("--out", type=Path, required=True)
    asm = sub.add_parser("assemble", help="assemble the flat release directory")
    asm.add_argument("--version", required=True)
    asm.add_argument("--out", type=Path, required=True)
    asm.add_argument("--input", type=Path, action="append", default=[])
    asm.add_argument("--images", type=Path, help="JSON list of {name, repository, digest}")
    asm.add_argument("--chart", type=Path, help="JSON object {name, repository, version, digest}")
    asm.add_argument("--repository", default="")
    asm.add_argument("--git-sha", default="")
    asm.add_argument("--ref", default="")
    asm.add_argument("--signed", action="store_true")
    pub = sub.add_parser("publish", help="print (default) or run the publishing plan")
    pub.add_argument("--dir", type=Path, required=True)
    pub.add_argument("--repository", required=True)
    pub.add_argument("--tag", required=True)
    pub.add_argument("--source", required=True, help="registry holding the signed artefacts (e.g. localhost:5000)")
    pub.add_argument("--target", required=True, help="registry namespace to publish to (e.g. ghcr.io/owner)")
    pub.add_argument("--pypi", action="store_true")
    pub.add_argument("--npm", action="store_true")
    pub.add_argument("--execute", action="store_true")
    return parser


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    devlib.configure_stdout()
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        if args.command == "version":
            print(resolve_version(args.root, ref_type=args.ref_type, ref_name=args.ref_name, requested=args.requested))
            return devlib.EXIT_OK
        if args.command == "tag-check":
            return tag_check(args.repository, args.sha, tag=args.tag, commit=args.commit)
        if args.command == "provenance":
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(provenance_predicate(env), indent=2) + "\n", encoding="utf-8")
            print(f"OK: provenance predicate -> {args.out}")
            return devlib.EXIT_OK
        if args.command == "assemble":
            images = json.loads(args.images.read_text(encoding="utf-8")) if args.images else []
            chart = json.loads(args.chart.read_text(encoding="utf-8")) if args.chart else None
            manifest = assemble(
                version=args.version,
                inputs=args.input,
                out=args.out,
                images=images,
                chart=chart,
                repository=args.repository,
                git_sha=args.git_sha,
                ref=args.ref,
                signed=args.signed,
            )
            print(f"OK: {len(manifest['assets'])} asset(s), {len(manifest['images'])} image(s) -> {args.out}")
            return devlib.EXIT_OK
        return publish(args, env)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return devlib.EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
