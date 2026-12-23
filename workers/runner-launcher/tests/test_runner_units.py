# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the launcher building blocks (no Docker engine required)."""

from __future__ import annotations

import io
import json
import os
import re
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import ConflictError, NotFoundError, PolicyDeniedError, UnsupportedError
from bugclone_domain.models.app import LeaseToken
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.build_context import BuildContextError, is_excluded, resolve_inside, stage_build_context
from bugclone_runner.compose_render import TARGET_CAP_DROP, per_service_limits, render_compose
from bugclone_runner.constants import (
    LABEL_EXECUTOR_ID,
    LABEL_EXPIRES_AT,
    LABEL_LEASE_ID,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    LABEL_SERVICE,
)
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.envs import ActorCredentials, SyntheticEnv, database_service, is_postgres, load_or_create_key
from bugclone_runner.images import RepoRootNotFoundError, find_repo_root, runner_build_argv
from bugclone_runner.naming import (
    built_image_tag,
    epoch_seconds,
    from_epoch_seconds,
    network_name,
    project_name,
    runtime8,
)
from bugclone_runner.policy import analyze_compose
from bugclone_runner.proc import minimal_env, run_process
from bugclone_runner.sandbox_state import SandboxRecord, list_records, read_record, sandbox_dir, write_record
from bugclone_runner.segments import plan_segments, sub_plan, total_actions, ui_plan_document
from bugclone_runner.tario import ArchiveError, build_tar, extract_regular_files, read_single_file

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"
EXPIRES = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)


# ------------------------------------------------------------------------------------- naming
@pytest.mark.req("FR-12")
def test_names_use_random_suffix_of_uuid7() -> None:
    assert runtime8(RUNTIME_ID) == "e625b01a3c"[-8:]
    assert project_name(RUNTIME_ID) == "bc-25b01a3c"
    assert network_name(RUNTIME_ID) == "bc-25b01a3c-net"
    assert built_image_tag(RUNTIME_ID, "api") == "bc-25b01a3c-api:sandbox"
    assert from_epoch_seconds(str(epoch_seconds(EXPIRES))) == EXPIRES


# ------------------------------------------------------------------------------------- compose
@pytest.mark.req("FR-11", "FR-12", "NFR-06", "T-05")
def test_rendered_compose_passes_policy_and_is_isolated(h: Any) -> None:
    manifest = h.compile_manifest(
        h.app_spec(
            services=[
                *h.app_spec().services,
                {
                    "name": "cache",
                    "role": "cache",
                    "image": "redis:7.4.1",
                    "volumes": [
                        {"name": "cache-data", "mount_path": "/data"},
                        {"name": "tmp", "mount_path": "/tmp", "kind": "tmpfs"},
                    ],
                },
            ],
            runtime={"profile": "hardened", "cpu_cores": 3, "memory_mib": 3072, "pids": 300},
        )
    )
    doc = render_compose(
        manifest,
        runtime_id=RUNTIME_ID,
        executor_id="exec-1",
        expires_at=EXPIRES,
        built_images={"api": built_image_tag(RUNTIME_ID, "api")},
        env_files={"api": "env/api.env"},
        lease_id="lease-1",
    )
    report = analyze_compose(doc, allow_reserved_labels=True)
    assert report.decision.allowed, report.decision.violations
    assert report.warnings == []
    assert doc["name"] == project_name(RUNTIME_ID)
    net = doc["networks"]["sandbox"]
    assert net == {**net, "name": network_name(RUNTIME_ID), "internal": True, "driver": "bridge"}
    assert net["labels"][LABEL_RUNTIME_ID] == RUNTIME_ID
    api = doc["services"]["api"]
    assert api["image"] == built_image_tag(RUNTIME_ID, "api") and api["pull_policy"] == "never"
    assert api["env_file"] == [{"path": "env/api.env", "format": "raw", "required": True}]
    assert api["runtime"] == "runsc"
    assert api["cap_drop"] == TARGET_CAP_DROP and api["security_opt"] == ["no-new-privileges:true"]
    assert (api["cpus"], api["mem_limit"], api["pids_limit"]) == (1.0, "1024m", 100)
    assert api["labels"][LABEL_SERVICE] == "api" and api["labels"][LABEL_ROLE] == "target"
    assert api["labels"][LABEL_EXECUTOR_ID] == "exec-1" and api["labels"][LABEL_LEASE_ID] == "lease-1"
    assert api["labels"][LABEL_EXPIRES_AT] == str(epoch_seconds(EXPIRES))
    assert api["expose"] == ["8080"] and "ports" not in api
    cache = doc["services"]["cache"]
    assert cache["volumes"] == [
        {"type": "volume", "source": "cache-data", "target": "/data"},
        {"type": "tmpfs", "target": "/tmp"},
    ]
    assert doc["volumes"] == {"cache-data": {"labels": net["labels"]}}
    assert doc["services"]["db"]["pull_policy"] == "missing"
    assert "env_file" not in doc["services"]["db"]
    yaml.safe_load(yaml.safe_dump(doc))


@pytest.mark.req("NFR-06")
def test_per_service_limits_floor(h: Any) -> None:
    manifest = h.compile_manifest(h.app_spec(runtime={"cpu_cores": 0.1, "memory_mib": 128, "pids": 16}))
    assert per_service_limits(manifest) == {"cpus": 0.1, "memory_mib": 64, "pids": 32}


# ------------------------------------------------------------------------------------- build context
@pytest.mark.req("T-31", "TH-02", "FR-13", "G-02")
def test_stage_build_context_strips_secrets_and_escaping_links(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (src / "pkg" / "main.py").write_text("print(1)\n", encoding="utf-8")
    for name in (".env", ".env.production", "id_ed25519", "cert.PEM", ".npmrc"):
        (src / name).write_text("secret\n", encoding="utf-8")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref\n", encoding="utf-8")
    (src / "pkg" / ".aws").mkdir()
    (src / "pkg" / ".aws" / "credentials").write_text("x\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("host secret\n", encoding="utf-8")
    links = True
    try:
        os.symlink(outside, src / "leak.txt")
        os.symlink(src / "pkg" / "main.py", src / "inner_link.py")
    except OSError:
        links = False  # symlinks need privileges on some Windows hosts
    staged = stage_build_context(src, tmp_path / "dest")
    names = {p.relative_to(staged.path).as_posix() for p in staged.path.rglob("*") if p.is_file()}
    expected = {"Dockerfile", "pkg/main.py"}
    if links:
        expected.add("inner_link.py")
        assert "leak.txt" in staged.skipped_links
        assert not (staged.path / "leak.txt").exists()
    assert names == expected
    assert {".env", ".env.production", "id_ed25519", "cert.PEM", ".npmrc", ".git", "pkg/.aws"} <= set(staged.excluded)


@pytest.mark.req("T-31", "TH-02")
def test_build_context_limits_and_resolution(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "big").write_bytes(b"x" * 2048)
    with pytest.raises(BuildContextError):
        stage_build_context(src, tmp_path / "d1", max_bytes=1024)
    with pytest.raises(BuildContextError):
        stage_build_context(tmp_path / "missing", tmp_path / "d2")
    assert resolve_inside(tmp_path, "src") == src.resolve()
    with pytest.raises(BuildContextError):
        resolve_inside(src, "../other")
    assert is_excluded(".ENV") and is_excluded("x.kdbx") and not is_excluded("environment.py")


# ------------------------------------------------------------------------------------- segments
@pytest.mark.req("FR-21", "FR-23", "FR-24")
def test_plan_segments_group_by_executor_across_phases() -> None:
    plan = ExecutablePlan.model_validate(
        {
            "plan_hash": "h",
            "oracle_id": "o",
            "requests": {"r": {"path": "/"}},
            "commands": {"c": {"command_id": "c", "argv": ["true"], "service": "api"}},
            "variables": {"a": 1},
            "setup": [{"kind": "http", "request": "r"}, {"kind": "wait", "ms": 1}],
            "actions": [{"kind": "http", "request": "r"}, {"kind": "command", "command": "c"}],
            "observe": [
                {"kind": "ui", "steps": [{"action": "goto", "url": "/"}]},
                {"kind": "ui", "steps": [{"action": "screenshot"}]},
                {"kind": "http", "request": "r"},
            ],
        }
    )
    segments = plan_segments(plan)
    assert [(s.kind, len(s.items)) for s in segments] == [("runner", 3), ("command", 1), ("ui", 2), ("runner", 1)]
    assert [(i.phase, i.index) for i in segments[0].items] == [("setup", 0), ("setup", 1), ("actions", 0)]
    assert total_actions(plan) == 7
    sub = sub_plan(plan, segments[0], {"b": 2})
    assert (len(sub.setup), len(sub.actions), len(sub.observe)) == (2, 1, 0)
    assert sub.variables == {"a": 1, "b": 2} and sub.has_ui is False
    doc = ui_plan_document(segments[2], {"web": "http://web:3000"})
    assert doc["artifacts_dir"] == "/out/artifacts"
    assert [(i["phase"], i["action_index"]) for i in doc["items"]] == [("observe", 0), ("observe", 1)]
    assert doc["items"][0]["action"]["kind"] == "ui"
    json.dumps(doc)


# ------------------------------------------------------------------------------------- tar io
@pytest.mark.req("FR-24", "NFR-18")
def test_tar_round_trip_and_jail(tmp_path: Path) -> None:
    data = build_tar({"plan.json": b"{}", "context.json": b"[]"})
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = {m.name: m for m in tar.getmembers()}
    assert members["plan.json"].uid == 10001 and members["plan.json"].mode == 0o640
    with pytest.raises(ArchiveError):
        build_tar({"../escape": b"x"})
    assert read_single_file(build_tar({"receipt.json": b"abc"}), max_bytes=10) == b"abc"
    with pytest.raises(ArchiveError):
        read_single_file(build_tar({"receipt.json": b"abcdef"}), max_bytes=3)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, payload in (("out/ui-result.json", b"{}"), ("out/artifacts/s.png", b"png"), ("out/../../evil", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        link = tarfile.TarInfo("out/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    written = extract_regular_files(buf.getvalue(), tmp_path / "x", max_total_bytes=1024)
    rel = sorted(p.relative_to((tmp_path / "x").resolve()).as_posix() for p in written)
    assert rel == ["artifacts/s.png", "ui-result.json"]
    assert not (tmp_path / "evil").exists()
    with pytest.raises(ArchiveError):
        extract_regular_files(buf.getvalue(), tmp_path / "y", max_total_bytes=3)


# ------------------------------------------------------------------------------------- env values
@pytest.mark.req("TH-13", "FR-10")
def test_synthetic_env_values(tmp_path: Path, h: Any) -> None:
    key = load_or_create_key(tmp_path / "k" / ".launcher.key")
    assert load_or_create_key(tmp_path / "k" / ".launcher.key") == key and len(key) == 32
    manifest = h.compile_manifest(h.app_spec())
    db, api = manifest.services
    env = SyntheticEnv(key)
    db_env = env.injected_env(RUNTIME_ID, manifest, db)
    assert set(db_env) == {"POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"}
    assert db_env["POSTGRES_PASSWORD"].startswith("bcx") and len(db_env["POSTGRES_PASSWORD"]) == 32
    assert env.injected_env(RUNTIME_ID, manifest, db) == db_env, "deterministic per runtime"
    assert env.injected_env("other-runtime", manifest, db) != db_env, "unique per runtime"
    url = env.injected_env(RUNTIME_ID, manifest, api)["DATABASE_URL"]
    ep = env.database_endpoint(RUNTIME_ID, manifest, db)
    assert url == f"postgresql://{ep.user}:{ep.password}@db:5432/{ep.dbname}"
    assert set(env.all_injected_values(RUNTIME_ID, manifest)) >= {ep.password, url}
    supplied = SyntheticEnv(key, {"db.POSTGRES_USER": "app"})
    assert supplied.database_endpoint(RUNTIME_ID, manifest, db).user in {"app", db_env["POSTGRES_USER"]}
    assert database_service(manifest) is db and is_postgres(db) and not is_postgres(api)


@pytest.mark.req("TH-13")
def test_actor_credentials_reject_header_injection() -> None:
    creds = ActorCredentials({"alice": {"Authorization": "Bearer t"}})
    assert creds.resolve("rt", "alice").headers == {"Authorization": "Bearer t"}  # type: ignore[union-attr]
    assert creds.resolve("rt", "bob") is None
    assert ActorCredentials().resolve("rt", "alice") is None
    with pytest.raises(ValueError):
        ActorCredentials({"eve": {"X": "a\r\nInjected: 1"}}).resolve("rt", "eve")
    dynamic = ActorCredentials(lambda runtime_id, actor: {"X-Actor": f"{actor}@{runtime_id}"})
    assert dynamic.resolve("rt", "carol").headers == {"X-Actor": "carol@rt"}  # type: ignore[union-attr]


# ------------------------------------------------------------------------------------- state
@pytest.mark.req("TH-14", "NFR-13")
def test_sandbox_state_round_trip(tmp_path: Path, h: Any) -> None:
    manifest = h.compile_manifest(h.app_spec())
    record = SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="e",
        manifest=manifest,
        created_at=EXPIRES,
        expires_at=EXPIRES,
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
    )
    write_record(tmp_path, record)
    assert read_record(tmp_path, RUNTIME_ID) == record
    assert [r.runtime_id for r in list_records(tmp_path)] == [RUNTIME_ID]
    with pytest.raises(NotFoundError):
        read_record(tmp_path, "missing")
    for bad in ("../x", "a/b", "", "x" * 65, "C:"):
        with pytest.raises(NotFoundError):
            sandbox_dir(tmp_path, bad)


# ------------------------------------------------------------------------------------- subprocess
@pytest.mark.req("TH-13", "FR-16", "G-07")
async def test_run_process_bounds_and_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setenv("BCTEST_SECRET_TOKEN", "never-forwarded")
    env = minimal_env()
    assert "BCTEST_SECRET_TOKEN" not in env and env["DOCKER_CLI_HINTS"] == "false"
    out = await run_process([sys.executable, "-c", "print('x' * 5000)"], max_output=100, env=env)
    assert out.ok and out.stdout_truncated and len(out.stdout) <= 100
    slow = await run_process([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.5, env=env)
    assert slow.timed_out and not slow.ok
    echo = await run_process(
        [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"], input_bytes=b"abc", env=env
    )
    assert echo.text() == "ABC"
    with pytest.raises(FileNotFoundError):
        await run_process(["bctest-definitely-not-a-binary"], env=env)


# ------------------------------------------------------------------------------------- runner without docker
def _offline_runner(tmp_path: Path) -> DockerRunner:
    return DockerRunner(home=tmp_path / "home", docker=DockerCLI(docker=str(tmp_path / "no-docker-here")))


@pytest.mark.req("FR-11", "T-30")
async def test_preflight_without_docker_is_blocked(tmp_path: Path) -> None:
    reports = await _offline_runner(tmp_path).preflight()
    assert [(r.component, r.level) for r in reports] == [("docker-cli", SupportLevel.BLOCKED)]
    assert reports[0].remediation


@pytest.mark.req("FR-11", "T-05", "T-06")
async def test_provision_policy_gates(tmp_path: Path, h: Any) -> None:
    runner = _offline_runner(tmp_path)
    cluster = h.compile_manifest(
        h.app_spec(
            services=[{"name": "db", "role": "target_database", "image": "postgres:16.16-alpine"}],
            api_service=None,
            runtime={"profile": "cluster"},
        )
    )
    with pytest.raises(UnsupportedError):
        await runner.provision(h.approved(cluster), h.lease())
    from bugclone_domain.enums import ApprovalType

    egress = h.compile_manifest(
        h.app_spec(runtime={"allow_egress": ["api.example.com"]}), granted={ApprovalType.ALLOW_TARGET_EXTERNAL_SANDBOX}
    )
    with pytest.raises(PolicyDeniedError):
        await runner.provision(h.approved(egress), h.lease())
    tampered = h.compile_manifest(h.app_spec())
    tampered = tampered.model_copy(update={"labels": {**tampered.labels, "org.bugclone.run_id": "x"}})
    with pytest.raises(PolicyDeniedError):
        await runner.provision(h.approved(tampered), h.lease())
    expired = LeaseToken(lease_id="l", holder="t", expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with pytest.raises(ConflictError):
        await runner.provision(h.approved(h.compile_manifest(h.app_spec())), expired)
    assert list_records(tmp_path / "home") == []


@pytest.mark.req("FR-14", "TH-14")
async def test_unknown_runtime_and_offline_cleanup(tmp_path: Path) -> None:
    runner = _offline_runner(tmp_path)
    receipt = await runner.execute_plan(
        RUNTIME_ID,
        ExecutablePlan(plan_hash="h", oracle_id="o"),
        run_id="r",
        candidate_hash=None,
        limits=ExecutionLimits(),
    )
    assert receipt.infra.errors == ["sandbox_not_found"] and not receipt.infra.target_healthy
    cleanup = await runner.cleanup(RUNTIME_ID, "manual")
    assert not cleanup.cleaned and cleanup.errors == ["docker_engine_unreachable:manual_cleanup_required"]
    assert await runner.collect_logs(RUNTIME_ID) == {}


# ------------------------------------------------------------------------------------- images / CLI
@pytest.mark.req("FR-17")
def test_runner_image_build_argv(tmp_path: Path) -> None:
    root = find_repo_root(Path(__file__).resolve())
    assert (root / "packages" / "domain").is_dir()
    argv = runner_build_argv(root, docker="docker", no_cache=True)
    assert argv[:2] == ["docker", "build"]
    assert argv[argv.index("--file") + 1].endswith(os.path.join("runner-images", "runner", "Dockerfile"))
    assert argv[argv.index("--tag") + 1] == "bugclone/runner:dev"
    assert "--no-cache" in argv and argv[-1] == str(root)
    with pytest.raises(RepoRootNotFoundError):
        find_repo_root(tmp_path)


@pytest.mark.req("FR-17")
def test_cli_images_build_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    from bugclone_runner.__main__ import main

    assert main(["images", "build", "--dry-run", "--tag", "bctest/runner:dry"]) == 0
    argv = json.loads(capsys.readouterr().out)
    assert "bctest/runner:dry" in argv and "build" in argv


@pytest.mark.req("FR-11")
def test_runner_image_dockerfile_is_pinned_and_unprivileged() -> None:
    root = find_repo_root(Path(__file__).resolve())
    text = (root / "infrastructure" / "runner-images" / "runner" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"python:3\.12\.\d+-slim-\w+@sha256:[0-9a-f]{64}", text) and ":latest" not in text
    assert "USER 10001:10001" in text
    assert 'ENTRYPOINT ["python", "-m", "bugclone_runner.sandbox_exec"]' in text
    ignore = (root / "infrastructure" / "runner-images" / "runner" / "Dockerfile.dockerignore").read_text(
        encoding="utf-8"
    )
    assert ignore.splitlines()[2] == "*"
