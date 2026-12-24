# SPDX-License-Identifier: Apache-2.0
"""CLI contract: JSON output, exit codes, errors, projects/cases/artifacts/tokens."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_cli.exit_codes import Expect, campaign_outcome, run_outcome
from bugclone_domain.enums import ExitCode
from bugclone_domain.models.api import CampaignOut, RunOut

BASE = "http://127.0.0.1:7460"


def envelope(code: str, message: str = "nope", **details: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "request_id": "req-9", "details": details}}


@pytest.mark.req("FR-40", "FT-27")
def test_help_and_exit_code_map(cli: Any) -> None:
    result = cli("--help")
    assert result.exit_code == 0
    for command in ("init", "up", "doctor", "replay", "verify-fix", "discover", "export"):
        assert command in result.stdout
    codes = cli("exit-codes")
    assert codes.exit_code == 0
    for code in ("10", "11", "12", "13", "14", "15"):
        assert f"| {code}" in codes.stdout


@pytest.mark.req("FR-40")
def test_usage_errors_exit_13(cli: Any) -> None:
    result = cli("project", "create")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "--name" in result.stderr
    assert cli("no-such-command").exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("FR-40", "FR-01")
def test_project_create_json_is_stable(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    route = api.post("/projects").mock(return_value=httpx.Response(201, json=payloads.project))
    result = cli("project", "create", "--name", "demo", "--profile", "local-trusted", "--json")
    assert result.exit_code == 0, result.stderr
    data = as_json(result)
    assert data["id"] == "p1"
    assert list(data) == sorted(data)  # sorted keys: stable diffs
    assert json.loads(route.calls.last.request.content) == {"name": "demo", "profile": "local_trusted"}
    assert route.calls.last.request.headers["Authorization"] == "Bearer t-test"
    # the global flag works too and produces the same document
    assert as_json(cli("--json", "project", "create", "--name", "demo")) == data


@pytest.mark.req("FR-40", "FR-02")
def test_case_create_resolves_project_slug(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/projects/demo").mock(return_value=httpx.Response(404, json=envelope("NOT_FOUND")))
    api.get("/projects").mock(return_value=httpx.Response(200, json=payloads.page(payloads.project)))
    create = api.post("/projects/p1/cases").mock(return_value=httpx.Response(201, json=payloads.case))
    result = cli(
        "case", "create", "--project", "demo", "--title", "Overshipment", "--expected", "shipped <= ordered", "--json"
    )
    assert result.exit_code == 0, result.stderr
    body = json.loads(create.calls.last.request.content)
    assert body["title"] == "Overshipment"
    assert body["expected"] == {"kind": "predicate", "text": "shipped <= ordered"}
    assert body["idempotency_key"] == create.calls.last.request.headers["Idempotency-Key"]


@pytest.mark.req("FR-04", "FR-40")
def test_case_attach_uploads_then_attaches(cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.png"
    evidence.write_bytes(b"\x89PNG-bytes")
    api.get("/cases/c1").mock(return_value=httpx.Response(200, json=payloads.case))
    upload = api.post("/projects/p1/artifacts").mock(return_value=httpx.Response(201, json=payloads.artifact))
    attach = api.post("/cases/c1/artifacts").mock(
        return_value=httpx.Response(201, json={"case_id": "c1", "artifact": payloads.artifact, "role": "screenshot"})
    )
    result = cli("case", "attach", "c1", str(evidence), "--json")
    assert result.exit_code == 0, result.stderr
    assert b'name="role"' in upload.calls.last.request.content
    assert b"screenshot" in upload.calls.last.request.content
    assert json.loads(attach.calls.last.request.content)["artifact_id"] == "a1"
    assert "uploaded evidence.png" in result.stderr


@pytest.mark.req("FR-40", "T-21")
def test_approval_required_is_denial_with_envelope(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    api.post("/runs/r1/capsules").mock(
        return_value=httpx.Response(
            403, json=envelope("APPROVAL_REQUIRED", "export needs approval", approval_id="ap-5")
        )
    )
    result = cli("capsule", "request", "r1", "--json")
    assert result.exit_code == ExitCode.DENIED
    error = as_json(result)["error"]
    assert error["code"] == "APPROVAL_REQUIRED"
    assert error["details"]["approval_id"] == "ap-5"
    assert error["exit_code"] == 14
    assert "bugclone approval review ap-5" in result.stderr


@pytest.mark.req("FR-40", "T-01")
@pytest.mark.parametrize(
    ("status", "code", "exit_code"),
    [
        (404, "NOT_FOUND", ExitCode.INFRA_OR_CONFIG),
        (401, "UNAUTHENTICATED", ExitCode.DENIED),
        (403, "FORBIDDEN", ExitCode.DENIED),
        (403, "POLICY_DENIED", ExitCode.DENIED),
        (422, "VALIDATION_FAILED", ExitCode.INFRA_OR_CONFIG),
        (429, "BUDGET_EXHAUSTED", ExitCode.TIMEOUT_OR_CANCELLED),
    ],
)
def test_api_errors_map_to_exit_codes(cli: Any, api: respx.MockRouter, status: int, code: str, exit_code: int) -> None:
    api.get("/cases/c9").mock(return_value=httpx.Response(status, json=envelope(code)))
    result = cli("case", "show", "c9")
    assert result.exit_code == exit_code
    assert "error:" in result.stderr
    assert result.stdout == ""


@pytest.mark.req("FR-40", "NFR-25")
def test_connection_refused_is_infra_error_with_hint(cli: Any, api: respx.MockRouter) -> None:
    api.get("/cases/c1").mock(side_effect=httpx.ConnectError("refused"))
    result = cli("case", "show", "c1")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "bugclone up" in result.stderr


@pytest.mark.req("NFR-25", "FR-47")
def test_plain_http_to_remote_api_is_refused(cli: Any) -> None:
    result = cli("--api-url", "http://bugclone.example.com", "case", "show", "c1")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "plain HTTP" in result.stderr


@pytest.mark.req("FR-47", "NFR-25")
def test_token_shown_once_and_never_listed(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.post("/tokens").mock(return_value=httpx.Response(201, json=payloads.token))
    created = cli("token", "create", "--name", "ci", "--scope", "run:read")
    assert created.exit_code == 0, created.stderr
    assert created.stdout.strip() == "bct_plaintext_secret"
    assert "not be shown again" in created.stderr
    api.get("/tokens").mock(return_value=httpx.Response(200, json=[payloads.token]))
    listed = cli("token", "list", "--json")
    assert "bct_plaintext_secret" not in listed.stdout
    assert as_json(listed)["items"][0]["token"] is None


@pytest.mark.req("FR-47", "NFR-25")
def test_env_token_is_never_printed(cli: Any, api: respx.MockRouter) -> None:
    api.get("/me").mock(return_value=httpx.Response(401, json=envelope("UNAUTHENTICATED", "token revoked")))
    result = cli("me", "--json", env={"BUGCLONE_TOKEN": "bct_secret_from_env"})
    assert result.exit_code == ExitCode.DENIED
    assert "bct_secret_from_env" not in result.stdout + result.stderr


@pytest.mark.req("FR-43", "FR-01")
def test_project_delete_returns_approval(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    api.delete("/projects/p1").mock(
        return_value=httpx.Response(202, json={**payloads.approval, "approval_type": "DELETE_PROJECT"})
    )
    result = cli("project", "delete", "p1", "--json")
    assert result.exit_code == 0
    assert as_json(result)["approval_type"] == "DELETE_PROJECT"
    assert "bugclone approval review ap1" in result.stderr


@pytest.mark.req("FR-40")
def test_list_all_follows_cursors(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    second = {**payloads.project, "id": "p2", "slug": "other"}
    api.get("/projects").mock(
        side_effect=[
            httpx.Response(200, json=payloads.page(payloads.project, next_cursor="n1")),
            httpx.Response(200, json=payloads.page(second)),
        ]
    )
    data = as_json(cli("project", "list", "--all", "--json"))
    assert [p["id"] for p in data["items"]] == ["p1", "p2"]
    assert data["next_cursor"] is None


@pytest.mark.req("FR-40")
def test_human_list_output_is_a_table(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    api.get("/projects").mock(return_value=httpx.Response(200, json=payloads.page(payloads.project)))
    result = cli("project", "list")
    assert result.exit_code == 0
    assert result.stdout.splitlines()[0].split() == ["ID", "SLUG", "NAME", "STATUS", "MY_ROLE"]


@pytest.mark.req("FR-21", "FR-25", "FR-26")
@pytest.mark.parametrize(
    ("changes", "expect", "code"),
    [
        ({"status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION"}, None, ExitCode.DEFECT_REPRODUCED),
        ({"status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION"}, Expect.DEFECT, ExitCode.OK),
        ({"status": "COMPLETED", "verdict": "NO_REPRODUCTION"}, None, ExitCode.PASSED_WHERE_FAILURE_EXPECTED),
        ({"status": "COMPLETED", "verdict": "NO_REPRODUCTION"}, Expect.FIX, ExitCode.OK),
        ({"status": "COMPLETED", "verdict": "FLAKY"}, None, ExitCode.DIFFERENT_OR_UNKNOWN),
        ({"status": "COMPLETED", "verdict": "SYMPTOM_REPRODUCED"}, Expect.DEFECT, ExitCode.DIFFERENT_OR_UNKNOWN),
        ({"status": "FAILED"}, None, ExitCode.INFRA_OR_CONFIG),
        ({"status": "POLICY_DENIED"}, None, ExitCode.DENIED),
        ({"status": "CANCELLED"}, None, ExitCode.TIMEOUT_OR_CANCELLED),
        ({"status": "BUDGET_EXHAUSTED"}, None, ExitCode.TIMEOUT_OR_CANCELLED),
        ({"status": "COMPLETED", "kind": "verify_fix", "fix_verdict": "VERIFIED_ON_PATCH"}, None, ExitCode.OK),
        ({"status": "COMPLETED", "kind": "verify_fix", "fix_verdict": "REGRESSION_FOUND"}, None, 12),
        ({"status": "COMPLETED", "kind": "verify_fix", "fix_verdict": "INCONCLUSIVE"}, None, 12),
    ],
)
def test_run_outcome_mapping(payloads: Any, changes: dict[str, Any], expect: Expect | None, code: int) -> None:
    assert run_outcome(RunOut.model_validate({**payloads.run, **changes}), expect) == code


@pytest.mark.req("DT-01", "FR-40")
@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"status": "COMPLETED", "findings_count": 2, "verified_findings": 1}, ExitCode.DEFECT_REPRODUCED),
        ({"status": "BUDGET_EXHAUSTED", "findings_count": 2, "verified_findings": 1}, ExitCode.DEFECT_REPRODUCED),
        ({"status": "COMPLETED", "findings_count": 3, "verified_findings": 0}, ExitCode.DIFFERENT_OR_UNKNOWN),
        ({"status": "COMPLETED", "findings_count": 0}, ExitCode.OK),
        ({"status": "FAILED"}, ExitCode.INFRA_OR_CONFIG),
        ({"status": "POLICY_DENIED"}, ExitCode.DENIED),
        ({"status": "WAITING_APPROVAL"}, ExitCode.DENIED),
        ({"status": "CANCELLED"}, ExitCode.TIMEOUT_OR_CANCELLED),
    ],
)
def test_discovery_gate_mapping(payloads: Any, changes: dict[str, Any], code: int) -> None:
    assert campaign_outcome(CampaignOut.model_validate({**payloads.campaign, **changes})) == code


@pytest.mark.req("FR-40")
def test_profiles_list(cli: Any, as_json: Any) -> None:
    data = as_json(cli("profiles", "list", "--json"))
    assert [p["profile"] for p in data["items"]] == ["local_trusted", "hardened", "cluster"]


@pytest.mark.req("FR-41")
def test_mcp_serve_without_package_is_blocked(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bugclone_cli.runtime.module_available", lambda name: False)
    result = cli("mcp", "serve", "--transport", "stdio")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "bugclone_mcp is not installed" in result.stderr


@pytest.mark.req("FR-40")
def test_version_reports_api_build_or_unreachable(cli: Any, as_json: Any) -> None:
    with respx.mock() as router:
        router.get(f"{BASE}/healthz").mock(
            return_value=httpx.Response(200, json={"status": "ok", "build_version": "0.9.1"})
        )
        data = as_json(cli("version", "--json"))
    assert data["api"] == "0.9.1"
    assert data["capsule_schema"] == "bugclone.capsule.v1"
    with respx.mock() as router:
        router.get(f"{BASE}/healthz").mock(side_effect=httpx.ConnectError("down"))
        data = as_json(cli("version", "--json"))
    assert data["api"] is None
    assert data["api_error"]


def _command_paths() -> list[list[str]]:
    import typer

    from bugclone_cli.main import app

    paths: list[list[str]] = []

    def walk(command: Any, prefix: list[str]) -> None:
        paths.append(prefix)
        for name, sub in getattr(command, "commands", {}).items():
            if not getattr(sub, "hidden", False):
                walk(sub, [*prefix, name])

    walk(typer.main.get_command(app), [])
    return paths


@pytest.mark.req("FR-40")
def test_every_command_has_working_help(cli: Any) -> None:
    paths = _command_paths()
    assert len(paths) > 90
    for path in paths:
        result = cli(*path, "--help")
        assert result.exit_code == 0, (path, result.stdout, result.stderr)
        assert "Usage:" in result.stdout


@pytest.mark.req("FR-03", "NFR-25")
def test_source_add_sends_absolute_repo_path(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "demo-app"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)
    api.get("/projects/demo").mock(return_value=httpx.Response(200, json=payloads.project))
    route = api.post("/projects/p1/sources").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "s1",
                "project_id": "p1",
                "kind": "git_revision",
                "commit_sha": "a" * 40,
                "created_at": "2026-12-20T00:00:00Z",
            },
        )
    )
    result = cli("source", "add", "--repo", "./demo-app", "--commit", "a" * 40, "--project", "demo")
    assert result.exit_code == 0, result.stderr
    body = json.loads(route.calls.last.request.content)
    assert body["kind"] == "git_revision"
    assert Path(body["repo_path"]).is_absolute()
    assert Path(body["repo_path"]) == repo.resolve()
    assert cli("source", "add", "--project", "demo").exit_code == ExitCode.INFRA_OR_CONFIG
    assert cli("source", "add", "--repo", "./missing", "--project", "demo").exit_code == ExitCode.INFRA_OR_CONFIG


def _git_repo_with_commit(root: Path) -> tuple[Path, str]:
    import shutil
    import subprocess

    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    repo = root / "own-app"
    (repo / "service").mkdir(parents=True)
    (repo / "service" / "app.py").write_text("print('synthetic')\n", encoding="utf-8")
    env = {"GIT_CONFIG_GLOBAL": str(root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ.get("PATH", "")}
    for argv in (
        ["init", "-q", "-b", "main"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", "-A"],
        ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-q", "-m", "synthetic"],
    ):
        subprocess.run([git, "-C", str(repo), *argv], check=True, env=env, capture_output=True)
    sha = subprocess.run(
        [git, "-C", str(repo), "rev-parse", "HEAD"], check=True, env=env, capture_output=True, text=True
    ).stdout.strip()
    return repo, sha


@pytest.mark.req("FR-04", "FR-40")
def test_source_add_upload_packs_the_commit_and_registers_a_snapshot(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path
) -> None:
    # The Docker stack's API runs in a container: it cannot read a host checkout (and the request does not come
    # from loopback), so --upload packs the commit on the client and registers it as a workspace snapshot.
    repo, sha = _git_repo_with_commit(tmp_path)
    api.get("/projects/demo").mock(return_value=httpx.Response(200, json=payloads.project))
    quarantined = {**payloads.artifact, "role": "source_snapshot", "media_type": "application/x-tar"}
    upload = api.post("/projects/p1/artifacts").mock(
        return_value=httpx.Response(201, json={**quarantined, "status": "QUARANTINED"})
    )
    api.get("/artifacts/a1").mock(return_value=httpx.Response(200, json={**quarantined, "status": "VALIDATED"}))
    route = api.post("/projects/p1/sources").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "s1",
                "project_id": "p1",
                "kind": "workspace_snapshot",
                "commit_sha": sha,
                "created_at": "2026-12-20T00:00:00Z",
            },
        )
    )
    result = cli(
        "source", "add", "--project", "demo", "--repo", str(repo), "--commit", "HEAD", "--subdir", "service", "--upload"
    )
    assert result.exit_code == 0, result.stderr
    content = upload.calls.last.request.content
    assert b"source_snapshot" in content
    assert b"service/app.py" in content  # a tar of the whole commit; the subdir is applied by the worker
    body = json.loads(route.calls.last.request.content)
    assert body["kind"] == "workspace_snapshot"
    assert body["snapshot_artifact_id"] == "a1"
    assert body["commit"] == sha
    assert body["subdir"] == "service"
    assert "repo_path" not in body


@pytest.mark.req("FR-04", "FR-40")
def test_source_add_upload_refuses_what_it_cannot_pack(cli: Any, tmp_path: Path) -> None:
    repo, _sha = _git_repo_with_commit(tmp_path)
    no_repo = cli("source", "add", "--project", "demo", "--repo-uri", "https://example.invalid/x.git", "--upload")
    assert no_repo.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "--repo" in no_repo.stderr
    dirty = cli("source", "add", "--project", "demo", "--repo", str(repo), "--upload", "--include-uncommitted")
    assert dirty.exit_code == ExitCode.INFRA_OR_CONFIG
    unknown = cli("source", "add", "--project", "demo", "--repo", str(repo), "--commit", "f" * 40, "--upload")
    assert unknown.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "not a commit" in unknown.stderr


@pytest.mark.req("FR-04", "FR-40")
def test_source_add_local_path_denied_suggests_upload(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path
) -> None:
    repo, sha = _git_repo_with_commit(tmp_path)
    api.get("/projects/demo").mock(return_value=httpx.Response(200, json=payloads.project))
    api.post("/projects/p1/sources").mock(
        return_value=httpx.Response(
            403,
            json=envelope(
                "POLICY_DENIED", "local repository paths are only accepted from loopback clients in local mode"
            ),
        )
    )
    result = cli("source", "add", "--project", "demo", "--repo", str(repo), "--commit", sha)
    assert result.exit_code == ExitCode.DENIED
    assert "--upload" in result.stderr


@pytest.mark.req("FR-04", "T-25")
def test_artifact_download_to_file(cli: Any, api: respx.MockRouter, tmp_path: Path, as_json: Any) -> None:
    api.post("/artifacts/a1/download-link").mock(
        return_value=httpx.Response(
            200, json={"url": "/api/v1/artifacts/a1/download?token=x", "expires_at": "2026-12-20T00:00:00Z"}
        )
    )
    api.get("/artifacts/a1/download").mock(return_value=httpx.Response(200, content=b"evidence"))
    target = tmp_path / "out.bin"
    data = as_json(cli("artifact", "download", "a1", "--output", str(target), "--json"))
    assert data["bytes"] == 8
    assert target.read_bytes() == b"evidence"
    exists = cli("artifact", "download", "a1", "--output", str(target))
    assert exists.exit_code == ExitCode.INFRA_OR_CONFIG
    api.post("/artifacts/a2/download-link").mock(return_value=httpx.Response(410, json=envelope("GONE", "revoked")))
    assert cli("artifact", "download", "a2", "--output", str(tmp_path / "x")).exit_code == ExitCode.INFRA_OR_CONFIG
