# SPDX-License-Identifier: Apache-2.0
"""Tests for the ``bugclone-verify`` composite action (integrations/github-action) with a fake CLI."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ACTION_DIR = Path(__file__).resolve().parents[3] / "integrations" / "github-action"
SCRIPT = ACTION_DIR / "scripts" / "bugclone_action.py"
SHA_PIN = re.compile(r"^[\w.\-]+/[\w.\-]+(?:/[\w.\-/]+)?@[0-9a-f]{40}$")

FAKE_CLI = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path

    args = sys.argv[1:]
    Path(os.environ["FAKE_ARGS_FILE"]).open("a", encoding="utf-8").write(json.dumps(args) + "\\n")
    Path(os.environ["FAKE_ENV_FILE"]).write_text(json.dumps(sorted(os.environ)), encoding="utf-8")
    if args[:2] == ["capsule", "inspect"]:
        print(json.dumps({"manifest": {"schema": "bugclone.capsule.v1", "files": 12}, "verified": True}))
        sys.exit(int(os.environ.get("FAKE_INSPECT_EXIT", "0")))
    print("progress: preparing sandbox", file=sys.stderr)
    print("using token ghp_abcdefghijklmnopqrstuvwxyz0123456789 for nothing", file=sys.stderr)
    result = {
        "report": {
            "verdict": os.environ.get("FAKE_VERDICT", "VERIFIED_REPRODUCTION"),
            "fix_verdict": os.environ.get("FAKE_FIX_VERDICT", "NOT_TESTED"),
            "summary": "Reproduced 3/3; contact dev@example.com",
            "headers": {"Authorization": "Bearer leaked-value"},
        }
    }
    print(json.dumps(result))
    sys.exit(int(os.environ.get("FAKE_EXIT", "10")))
    """
)


@pytest.fixture
def action() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bugclone_action_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    cli = tmp_path / "fake_cli.py"
    cli.write_text(FAKE_CLI, encoding="utf-8")
    capsule = tmp_path / "demo.bcz"
    capsule.write_bytes(b"PK\x03\x04 fake capsule")
    paths = {
        "root": tmp_path,
        "capsule": capsule,
        "output": tmp_path / "github_output.txt",
        "step_summary": tmp_path / "step_summary.md",
        "args": tmp_path / "args.jsonl",
        "env": tmp_path / "env.json",
        "reports": tmp_path / "reports",
    }
    monkeypatch.setenv("BUGCLONE_ACTION_CLI", json.dumps([sys.executable, str(cli)]))
    monkeypatch.setenv("FAKE_ARGS_FILE", str(paths["args"]))
    monkeypatch.setenv("FAKE_ENV_FILE", str(paths["env"]))
    monkeypatch.setenv("GITHUB_OUTPUT", str(paths["output"]))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(paths["step_summary"]))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("BUGCLONE_REPORT_DIR", str(paths["reports"]))
    monkeypatch.setenv("BUGCLONE_CAPSULE", str(capsule))
    monkeypatch.setenv("BUGCLONE_MODE", "replay")
    monkeypatch.setenv("BUGCLONE_EXPECT", "auto")
    # Secrets present on the runner must never reach the CLI.
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_runner_token_value")
    monkeypatch.setenv("ACTIONS_RUNTIME_TOKEN", "runtime-token")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.actions.example")
    monkeypatch.setenv("MY_DEPLOY_SECRET", "deploy")
    monkeypatch.setenv("NPM_AUTH_TOKEN", "npm")
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "github_env.txt"))
    monkeypatch.setenv("GITHUB_PATH", str(tmp_path / "github_path.txt"))
    return paths


def _outputs(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def _run_all(action: ModuleType) -> tuple[int, int]:
    assert action.main(["run"]) == 0
    assert action.main(["summarize"]) == 0
    return action.main(["gate"]), 0


@pytest.mark.req("FR-42", "FR-37", "TH-13", "T-17")
def test_replay_reproduces_defect_and_reports(action, workspace, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    gate, _ = _run_all(action)
    assert gate == 0
    calls = [json.loads(line) for line in workspace["args"].read_text(encoding="utf-8").splitlines()]
    assert calls[0] == ["capsule", "inspect", str(workspace["capsule"]), "--json"]
    assert calls[1] == ["replay", str(workspace["capsule"]), "--json", "--expect", "defect"]

    seen_env = set(json.loads(workspace["env"].read_text(encoding="utf-8")))
    for name in (
        "GITHUB_TOKEN",
        "ACTIONS_RUNTIME_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "MY_DEPLOY_SECRET",
        "NPM_AUTH_TOKEN",
        "BUGCLONE_ACTION_CLI",
        "GITHUB_ENV",
        "GITHUB_PATH",
        "GITHUB_OUTPUT",
        "GITHUB_STEP_SUMMARY",
    ):
        assert name not in seen_env, name
    assert "PATH" in seen_env or "Path" in seen_env

    outputs = _outputs(workspace["output"])
    assert outputs["verdict"] == "VERIFIED_REPRODUCTION"
    assert outputs["exit-code"] == "0" and outputs["outcome"] == "ok" and outputs["expectation-met"] == "true"

    reports = workspace["reports"]
    summary_text = (reports / "summary.json").read_text(encoding="utf-8")
    for leaked in ("leaked-value", "dev@example.com", "ghp_abcdef"):
        assert leaked not in summary_text
    assert "ghp_abcdef" not in (reports / "bugclone.log").read_text(encoding="utf-8")
    summary = json.loads(summary_text)
    assert summary["capsule_sha256"] and summary["inspect"]["verified"] is True
    assert not (reports / "raw-result.json").exists()

    suite = ET.parse(reports / "junit.xml").getroot()
    assert suite.tag == "testsuite" and suite.get("failures") == "0" and suite.get("errors") == "0"
    assert "Verdict | VERIFIED_REPRODUCTION" in workspace["step_summary"].read_text(encoding="utf-8")


@pytest.mark.req("FR-42", "FR-26")
@pytest.mark.parametrize(
    ("mode", "expect", "code", "met", "junit"),
    [
        ("replay", "auto", 10, True, None),
        ("replay", "auto", 11, False, "failure"),
        ("replay", "fix", 11, True, None),
        ("replay", "none", 11, True, None),
        ("replay", "auto", 12, False, "failure"),
        ("replay", "auto", 13, False, "error"),
        ("replay", "auto", 14, False, "error"),
        ("replay", "auto", 15, False, "error"),
        ("verify-fix", "auto", 0, True, None),
        ("verify-fix", "auto", 12, False, "failure"),
        ("verify-fix", "auto", 11, False, "failure"),
    ],
)
def test_expectation_matrix(action, workspace, monkeypatch, mode, expect, code, met, junit) -> None:
    monkeypatch.setenv("BUGCLONE_MODE", mode)
    monkeypatch.setenv("BUGCLONE_EXPECT", expect)
    monkeypatch.setenv("BUGCLONE_SOURCE", "src_0190f5a27c3d")
    monkeypatch.setenv("FAKE_EXIT", str(code))
    monkeypatch.setenv("FAKE_FIX_VERDICT", "VERIFIED_ON_PATCH")
    gate, _ = _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["expectation_met"] is met
    assert gate == (0 if met else 1)
    suite = ET.parse(workspace["reports"] / "junit.xml").getroot()
    case = suite.find("testcase")
    assert case is not None
    if junit is None:
        assert case.find("failure") is None and case.find("error") is None
    else:
        assert case.find(junit) is not None
    if mode == "verify-fix":
        calls = [json.loads(line) for line in workspace["args"].read_text(encoding="utf-8").splitlines()]
        assert calls[-1][:4] == ["verify-fix", str(workspace["capsule"]), "--source", "src_0190f5a27c3d"]
        assert summary["verdict"] == "VERIFIED_ON_PATCH"


@pytest.mark.req("FR-42", "T-16")
def test_manifest_verification_failure_stops_before_replay(action, workspace, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_INSPECT_EXIT", "14")
    gate, _ = _run_all(action)
    assert gate == 1
    calls = workspace["args"].read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1  # replay never ran
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["outcome"] == "denied" and "manifest" in summary["message"]


@pytest.mark.req("FR-42")
def test_missing_cli_capsule_or_source_is_infrastructure(action, workspace, monkeypatch) -> None:
    monkeypatch.delenv("BUGCLONE_ACTION_CLI")
    monkeypatch.setenv("BUGCLONE_CLI", str(workspace["root"] / "missing-bugclone"))
    monkeypatch.setenv("PATH", str(workspace["root"] / "empty-bin"))
    gate, _ = _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert gate == 1 and summary["exit_code"] == 13 and "not installed" in summary["message"]

    monkeypatch.setenv("BUGCLONE_CAPSULE", str(workspace["root"] / "missing.bcz"))
    _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["outcome"] == "infrastructure_error" and "capsule" in summary["message"]

    monkeypatch.setenv("BUGCLONE_CAPSULE", str(workspace["capsule"]))
    monkeypatch.setenv("BUGCLONE_TIMEOUT_MINUTES", "soon")
    _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == 13 and "timeout-minutes" in summary["message"]

    monkeypatch.setenv("BUGCLONE_TIMEOUT_MINUTES", "5")
    monkeypatch.setenv("BUGCLONE_MODE", "verify-fix")
    monkeypatch.setenv("BUGCLONE_SOURCE", "bad source; rm -rf /")
    _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == 13 and "source" in summary["message"]


@pytest.mark.req("FR-42")
def test_summarize_without_run_and_fail_on_never(action, workspace, monkeypatch) -> None:
    assert action.main(["summarize"]) == 0
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["outcome"] == "infrastructure_error"
    assert action.main(["gate"]) == 1
    monkeypatch.setenv("BUGCLONE_FAIL_ON", "never")
    assert action.main(["gate"]) == 0


@pytest.mark.req("FR-42", "TH-10")
def test_install_plan_pins_versions_and_rejects_option_injection(action, workspace, monkeypatch, capsys) -> None:
    venv = workspace["root"] / "venv"
    assert action.main(["install", "--dry-run", "--venv", str(venv)]) == 0
    commands = json.loads(capsys.readouterr().out)
    assert commands[0][1:3] == ["-m", "venv"]
    assert commands[-1][-1] == "bugclone-cli==1.0.0"

    requirements = workspace["root"] / "req.txt"
    requirements.write_text("bugclone-cli==0.9.0 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
    monkeypatch.setenv("BUGCLONE_REQUIREMENTS_FILE", str(requirements))
    assert action.main(["install", "--dry-run", "--venv", str(venv)]) == 0
    commands = json.loads(capsys.readouterr().out)
    assert "--require-hashes" in commands[-1] and "--only-binary=:all:" in commands[-1]
    monkeypatch.delenv("BUGCLONE_REQUIREMENTS_FILE")

    for bad in ("--index-url=https://evil.example/simple", "bugclone-cli", "bugclone-cli>=0.9", "x==1; rm -rf /"):
        monkeypatch.setenv("BUGCLONE_INSTALL_SPEC", bad)
        with pytest.raises(SystemExit):
            action.main(["install", "--dry-run", "--venv", str(venv)])
    monkeypatch.delenv("BUGCLONE_INSTALL_SPEC")
    monkeypatch.setenv("BUGCLONE_VERSION", "latest")
    with pytest.raises(SystemExit):
        action.main(["install", "--dry-run", "--venv", str(venv)])


@pytest.mark.req("FR-42", "TH-13")
def test_outputs_are_single_line_and_redacted(action, workspace) -> None:
    action.set_outputs({"verdict": "A\nmalicious=1", "token": "ghp_abcdefghijklmnopqrstuvwxyz0123456789"})
    outputs = _outputs(workspace["output"])
    assert outputs["verdict"] == "A malicious=1"
    assert "ghp_" not in outputs["token"]
    assert action.md("<script>|@octocat") == "&lt;script&gt;\\|@​octocat"


# --------------------------------------------------------------------------------- action.yml
def _action_yaml() -> dict[str, Any]:
    return yaml.safe_load((ACTION_DIR / "action.yml").read_text(encoding="utf-8"))


@pytest.mark.req("FR-42", "TH-10", "TH-05")
def test_action_definition_is_pinned_and_injection_safe() -> None:
    action = _action_yaml()
    assert action["name"] == "bugclone-verify"
    assert action["runs"]["using"] == "composite"
    assert action["inputs"]["capsule"]["required"] is True
    assert {"verdict", "exit-code", "outcome", "report-path", "junit-path"} <= set(action["outputs"])
    steps = action["runs"]["steps"]
    uses = [s["uses"] for s in steps if "uses" in s]
    assert uses and all(SHA_PIN.match(u) for u in uses), uses
    assert any(u.startswith("actions/upload-artifact@") for u in uses)
    for step in steps:
        if "run" in step:
            assert "${{" not in step["run"], step["name"]
            assert step["shell"] == "bash"
    summarize = next(s for s in steps if s.get("id") == "summarize")
    assert summarize["if"] == "always()"


@pytest.mark.req("FR-42", "TH-10")
def test_readme_example_workflows_are_safe() -> None:
    readme = (ACTION_DIR / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```yaml\n(.*?)```", readme, flags=re.S)
    assert len(blocks) >= 2
    for block in blocks:
        workflow = yaml.safe_load(block)
        triggers = workflow.get("on") or workflow.get(True)
        assert "pull_request_target" not in triggers
        assert workflow["permissions"] == {"contents": "read"}
        for job in workflow["jobs"].values():
            for step in job["steps"]:
                if "run" in step:
                    assert "${{" not in step["run"]
                uses = step.get("uses", "")
                if uses.startswith("actions/"):
                    assert SHA_PIN.match(uses), uses
                if uses.startswith("actions/checkout@"):
                    assert step["with"]["persist-credentials"] is False


MISMATCH_CLI = textwrap.dedent(
    """
    import json, sys

    args = sys.argv[1:]
    if args[:2] == ["capsule", "inspect"]:
        print(json.dumps({"manifest": {"schema": "bugclone.capsule.v1", "files": 12}, "verified": True}))
        sys.exit(0)
    print("replay blocked: the dependency lockfile differs from the capsule", file=sys.stderr)
    print(json.dumps({"result": {
        "status": "FAILED",
        "blocked": True,
        "error_code": "PREREQUISITE_MISMATCH",
        "message": "requirements.txt differs from the lockfile recorded in the capsule",
        "remediation": "check out the recorded source revision or restore the locked requirements.txt",
    }}))
    sys.exit(13)
    """
)


@pytest.mark.req("FR-42", "T-18")
def test_verify_fix_reports_verified_on_patch_and_a_patch_that_does_not_fix_fails(
    action, workspace, monkeypatch
) -> None:
    monkeypatch.setenv("BUGCLONE_MODE", "verify-fix")
    monkeypatch.setenv("BUGCLONE_SOURCE", "src_0190f5a27c3d")
    monkeypatch.setenv("FAKE_EXIT", "0")
    monkeypatch.setenv("FAKE_FIX_VERDICT", "VERIFIED_ON_PATCH")
    gate, _ = _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert gate == 0 and summary["expectation_met"] is True
    assert summary["verdict"] == "VERIFIED_ON_PATCH" and summary["outcome"] == "ok"
    assert _outputs(workspace["output"])["verdict"] == "VERIFIED_ON_PATCH"
    calls = [json.loads(line) for line in workspace["args"].read_text(encoding="utf-8").splitlines()]
    assert calls[-1][:4] == ["verify-fix", str(workspace["capsule"]), "--source", "src_0190f5a27c3d"]

    # the old failure still reproduces on the patched source: the job fails, never a pass
    monkeypatch.setenv("FAKE_EXIT", "10")
    monkeypatch.setenv("FAKE_FIX_VERDICT", "NOT_FIXED")
    gate, _ = _run_all(action)
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert gate == 1 and summary["expectation_met"] is False and summary["verdict"] == "NOT_FIXED"
    case = ET.parse(workspace["reports"] / "junit.xml").getroot().find("testcase")
    assert case is not None and case.find("failure") is not None


@pytest.mark.req("FR-42", "T-24")
def test_a_dependency_mismatch_on_the_runner_is_an_actionable_error_not_a_pass(action, workspace, monkeypatch) -> None:
    cli = workspace["root"] / "mismatch_cli.py"
    cli.write_text(MISMATCH_CLI, encoding="utf-8")
    monkeypatch.setenv("BUGCLONE_ACTION_CLI", json.dumps([sys.executable, str(cli)]))
    gate, _ = _run_all(action)
    assert gate == 1, "a blocked replay never passes the job"
    summary = json.loads((workspace["reports"] / "summary.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == 13 and summary["outcome"] == "infrastructure_error"
    assert summary["expectation_met"] is False and summary["verdict"] == "UNKNOWN"
    blocked = summary["result"]["result"]
    assert blocked["blocked"] is True and blocked["error_code"] == "PREREQUISITE_MISMATCH"
    assert "restore the locked requirements.txt" in blocked["remediation"]
    case = ET.parse(workspace["reports"] / "junit.xml").getroot().find("testcase")
    assert case is not None and case.find("error") is not None and case.find("failure") is None
    assert _outputs(workspace["output"])["outcome"] == "infrastructure_error"
    assert "lockfile differs" in (workspace["reports"] / "bugclone.log").read_text(encoding="utf-8")
