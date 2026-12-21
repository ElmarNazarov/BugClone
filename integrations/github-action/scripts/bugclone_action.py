#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Helper for the ``bugclone-verify`` composite GitHub Action (standard library only).

Subcommands (all inputs arrive through environment variables, never through the shell):

* ``install``   create an isolated virtualenv and install the pinned BugClone CLI.
* ``run``       verify the capsule manifest (``bugclone capsule inspect``), then run
                ``bugclone replay`` or ``bugclone verify-fix`` with a scrubbed environment.
                Always exits 0 so that the report is produced; the ``gate`` step decides.
* ``summarize`` turn the raw result into a sanitized ``summary.json``, a JUnit XML report,
                step outputs and a job summary (runs even when earlier steps failed).
* ``gate``      fail the job when the chosen expectation was not met.

Exit semantics follow the BugClone CLI (spec 10.2): 0 ok, 10 replay matched the expected
failure, 11 passed where the failure was expected, 12 different/unknown/flaky, 13 infrastructure
or configuration, 14 denied, 15 timeout or cancelled.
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
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_DEFECT_REPRODUCED = 10
EXIT_PASSED = 11
EXIT_INCONCLUSIVE = 12
EXIT_INFRASTRUCTURE = 13
EXIT_DENIED = 14
EXIT_TIMEOUT = 15

OUTCOMES = {
    EXIT_OK: "ok",
    EXIT_DEFECT_REPRODUCED: "defect_reproduced",
    EXIT_PASSED: "passed",
    EXIT_INCONCLUSIVE: "inconclusive",
    EXIT_INFRASTRUCTURE: "infrastructure_error",
    EXIT_DENIED: "denied",
    EXIT_TIMEOUT: "timeout",
}
ERROR_CODES = {EXIT_INFRASTRUCTURE, EXIT_DENIED, EXIT_TIMEOUT}

MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_LOG_CHARS = 200_000
RAW_RESULT = "raw-result.json"
SUMMARY = "summary.json"
JUNIT = "junit.xml"
LOG = "bugclone.log"

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|b|rc|\.post|\.dev)\d+)*$")
_REQUIREMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*(?:\[[A-Za-z0-9,._\-]+\])?==[A-Za-z0-9.+!\-]+$")
_SOURCE_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,200}$")
_SECRET_ENV_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|API_KEY|ACCESS_KEY|SESSION|COOKIE|AUTH)", re.IGNORECASE
)
_DROPPED_ENV_PREFIXES = ("ACTIONS_", "INPUT_", "GITHUB_TOKEN", "BUGCLONE_ACTION_")
# Workflow command files: replayed code must not be able to set outputs, env vars or PATH for later steps.
_DROPPED_ENV_NAMES = frozenset({"GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT", "GITHUB_STATE", "GITHUB_STEP_SUMMARY"})
_SENSITIVE_KEY_RE = re.compile(
    r"^(?:authorization|cookie|set-cookie|password|passwd|secret|client_secret|token|access_token|refresh_token|"
    r"id_token|api_key|apikey|private_key|session|session_id|dsn)$",
    re.IGNORECASE,
)
_REDACTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")),
    ("canary", re.compile(r"\bbcx_canary_[A-Za-z0-9]{6,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}")),
    ("slack_token", re.compile(r"\bxox[abposre]-[A-Za-z0-9\-]{10,}")),
    ("slack_webhook", re.compile(r"https://hooks\.slack\.com/[A-Za-z0-9_\-/]+")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    # Patterns with a capture group keep group 1 (the label) and redact the rest of the match.
    ("credentials_in_url", re.compile(r"(://)[^\s/?#@:\[]+(?::[^\s/?#@]*)?(?=@)")),
    ("authorization", re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer |basic |token )?(?!\[REDACTED)[^\s\"',;]+")),
    ("bearer_token", re.compile(r"(?i)(bearer\s+)(?!\[REDACTED)[A-Za-z0-9\-._~+/]{8,}=*")),
    (
        "secret_value",
        re.compile(
            r"(?i)((?:password|passwd|secret|token|api_key|apikey)[\"']?\s*[:=]\s*[\"']?)(?!\[REDACTED)[^\s&\"'<>,;]{3,}"
        ),
    ),
    ("email", re.compile(r"(?<![\w.+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
)


# ------------------------------------------------------------------------------------- helpers
def redact(text: str) -> str:
    for kind, pattern in _REDACTIONS:
        placeholder = f"[REDACTED:{kind}]"
        if pattern.groups:
            text = pattern.sub(lambda m, p=placeholder: m.group(1) + p, text)
        else:
            text = pattern.sub(placeholder, text)
    return text


def redact_json(value: Any, depth: int = 0) -> Any:
    if depth > 32:
        return "[REDACTED:depth_limit]"
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY_RE.match(str(key)) and item not in (None, "", [], {}):
                out[str(key)] = "[REDACTED:sensitive_field]"
            else:
                out[str(key)] = redact_json(item, depth + 1)
        return out
    if isinstance(value, list):
        return [redact_json(item, depth + 1) for item in value]
    return value


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def single_line(value: object, limit: int = 500) -> str:
    text = re.sub(r"[\r\n\x00]+", " ", str(value))
    return redact(text)[:limit]


def set_outputs(values: dict[str, object]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    lines = [f"{key}={single_line(value)}" for key, value in values.items()]
    if path:
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        print("\n".join(lines))


def append_step_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(markdown)


def md(value: object) -> str:
    text = single_line(value, 300)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")
    return re.sub(r"@(?=\w)", "@​", text)


def notice(level: str, message: str) -> None:
    print(f"::{level}::{single_line(message, 1000)}")


def report_dir() -> Path:
    raw = env("BUGCLONE_REPORT_DIR", "bugclone-report") or "bugclone-report"
    path = Path(raw)
    if not path.is_absolute():
        path = Path(env("GITHUB_WORKSPACE", os.getcwd())) / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scrubbed_environment() -> dict[str, str]:
    """Environment for the CLI: no tokens, secrets or Actions runtime credentials (untrusted PR code)."""
    clean: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in _DROPPED_ENV_NAMES or upper.startswith(_DROPPED_ENV_PREFIXES) or _SECRET_ENV_RE.search(upper):
            continue
        clean[key] = value
    clean["BUGCLONE_NONINTERACTIVE"] = "1"
    clean["NO_COLOR"] = "1"
    return clean


def resolve_cli() -> list[str] | None:
    override = os.environ.get("BUGCLONE_ACTION_CLI")
    if override:
        argv = json.loads(override)
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise SystemExit("BUGCLONE_ACTION_CLI must be a JSON list of strings")
        return argv
    configured = env("BUGCLONE_CLI")
    if configured and Path(configured).is_file():
        return [configured]
    found = shutil.which("bugclone")
    return [found] if found else None


def expectation(mode: str, expect: str) -> str:
    if expect in ("defect", "fix", "none"):
        return expect
    return "fix" if mode == "verify-fix" else "defect"


def expectation_met(mode: str, expect: str, code: int) -> bool:
    if code in ERROR_CODES or code == EXIT_INCONCLUSIVE:
        return False
    if expect == "none":
        return code in (EXIT_OK, EXIT_DEFECT_REPRODUCED, EXIT_PASSED)
    if mode == "verify-fix":
        return code == EXIT_OK if expect == "fix" else code in (EXIT_OK, EXIT_DEFECT_REPRODUCED)
    if expect == "defect":
        return code in (EXIT_OK, EXIT_DEFECT_REPRODUCED)
    return code in (EXIT_OK, EXIT_PASSED)


def find_key(value: Any, *names: str, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, dict):
        for name in names:
            if isinstance(value.get(name), str | int | float) and not isinstance(value.get(name), bool):
                return value[name]
        for nested in ("report", "result", "verification", "run", "data"):
            found = find_key(value.get(nested), *names, depth=depth + 1)
            if found is not None:
                return found
    return None


def parse_json_output(raw: bytes) -> Any:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        # Tolerate progress lines before the final JSON document.
        last = text.splitlines()[-1]
        try:
            return json.loads(last)
        except ValueError:
            return None


def run_cli(argv: list[str], *, timeout_s: float, cwd: str | None) -> tuple[int, bytes, bytes, float]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            env=scrubbed_environment(),
            timeout=timeout_s,
            cwd=cwd,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        return EXIT_TIMEOUT, exc.stdout or b"", (exc.stderr or b"") + b"\nbugclone-action: timed out", timeout_s
    except OSError as exc:
        return EXIT_INFRASTRUCTURE, b"", f"bugclone-action: cannot start the CLI ({exc.strerror})".encode(), 0.0
    return completed.returncode, completed.stdout[:MAX_OUTPUT_BYTES], completed.stderr, time.monotonic() - started


# ------------------------------------------------------------------------------------- install
def plan_install(python: str, venv: Path) -> list[list[str]]:
    version = env("BUGCLONE_VERSION", "0.9.0")
    spec = env("BUGCLONE_INSTALL_SPEC")
    requirements = env("BUGCLONE_REQUIREMENTS_FILE")
    venv_python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    pip = [str(venv_python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    commands = [[python, "-m", "venv", str(venv)]]
    if requirements:
        path = Path(requirements)
        if not path.is_file():
            raise SystemExit("requirements-file does not exist")
        commands.append([*pip, "--require-hashes", "--only-binary=:all:", "-r", str(path)])
        return commands
    if spec:
        if spec.startswith("-") or any(c.isspace() for c in spec) or ";" in spec:
            raise SystemExit("install-spec must be a single 'name==version' requirement or a local wheel path")
        if spec.endswith(".whl"):
            if not Path(spec).is_file():
                raise SystemExit("install-spec wheel file does not exist")
        elif not _REQUIREMENT_RE.match(spec):
            raise SystemExit("install-spec must pin an exact version (name==version) or name a local .whl file")
        commands.append([*pip, spec])
        return commands
    if not _VERSION_RE.match(version):
        raise SystemExit("bugclone-version must be an exact version such as 0.9.0")
    commands.append([*pip, f"bugclone-cli=={version}"])
    return commands


def cmd_install(args: argparse.Namespace) -> int:
    venv = Path(args.venv or Path(env("RUNNER_TEMP", os.getcwd())) / "bugclone-action" / "venv")
    commands = plan_install(sys.executable, venv)
    if args.dry_run:
        print(json.dumps(commands))
        return 0
    for argv in commands:
        result = subprocess.run(argv, check=False)
        if result.returncode != 0:
            notice("error", "installing the BugClone CLI failed; see the log above")
            return 1
    cli = venv / ("Scripts/bugclone.exe" if os.name == "nt" else "bin/bugclone")
    if not cli.is_file():
        notice("error", "the installed package does not provide the 'bugclone' command")
        return 1
    set_outputs({"cli": str(cli)})
    return 0


# ----------------------------------------------------------------------------------------- run
def cmd_run(args: argparse.Namespace) -> int:
    out = report_dir()
    mode = env("BUGCLONE_MODE", "replay") or "replay"
    expect = expectation(mode, env("BUGCLONE_EXPECT", "auto"))
    raw: dict[str, Any] = {"mode": mode, "expect": expect, "started_at": time.time()}

    def finish(code: int, message: str, **extra: Any) -> int:
        raw.update({"exit_code": code, "message": message, **extra})
        write_json(out / RAW_RESULT, raw)
        return 0

    if mode not in ("replay", "verify-fix"):
        return finish(EXIT_INFRASTRUCTURE, "mode must be 'replay' or 'verify-fix'")
    try:
        timeout_s = float(env("BUGCLONE_TIMEOUT_MINUTES", "60") or 60) * 60
    except ValueError:
        timeout_s = -1.0
    if not 0 < timeout_s <= 24 * 3600:
        return finish(EXIT_INFRASTRUCTURE, "timeout-minutes must be a number between 1 and 1440")
    capsule_input = env("BUGCLONE_CAPSULE")
    capsule = Path(capsule_input) if capsule_input else None
    if capsule is None or "\n" in capsule_input or not capsule.is_file():
        return finish(EXIT_INFRASTRUCTURE, "capsule input must name an existing capsule file")
    raw["capsule"] = capsule.name
    raw["capsule_sha256"] = file_sha256(capsule)
    capsule_arg = str(capsule) if capsule.is_absolute() or not capsule_input.startswith("-") else f"./{capsule}"
    source = env("BUGCLONE_SOURCE")
    if mode == "verify-fix" and not _SOURCE_RE.match(source):
        return finish(EXIT_INFRASTRUCTURE, "verify-fix needs the 'source' input (an approved BugClone source id)")

    cli = resolve_cli()
    if cli is None:
        return finish(
            EXIT_INFRASTRUCTURE,
            "the 'bugclone' CLI is not installed; keep the install step or set bugclone-version",
        )

    inspect_code, inspect_out, inspect_err, _ = run_cli(
        [*cli, "capsule", "inspect", capsule_arg, "--json"], timeout_s=600, cwd=args.cwd
    )
    inspect_json = parse_json_output(inspect_out)
    raw["inspect"] = redact_json(inspect_json) if inspect_json is not None else None
    log_parts = ["$ bugclone capsule inspect", redact(inspect_err.decode("utf-8", errors="replace"))]
    if inspect_code != EXIT_OK:
        (out / LOG).write_text("\n".join(log_parts)[-MAX_LOG_CHARS:], encoding="utf-8")
        code = inspect_code if inspect_code in OUTCOMES else EXIT_INFRASTRUCTURE
        return finish(code, "capsule manifest verification failed (bugclone capsule inspect)", phase="inspect")

    if mode == "replay":
        argv = [*cli, "replay", capsule_arg, "--json"]
        if expect in ("defect", "fix"):
            argv += ["--expect", expect]
    else:
        argv = [*cli, "verify-fix", capsule_arg, "--source", source, "--json"]
        if expect == "defect":
            argv += ["--expect", "defect"]
    code, stdout, stderr, duration = run_cli(argv, timeout_s=timeout_s, cwd=args.cwd)
    log_parts += [f"$ bugclone {mode}", redact(stderr.decode("utf-8", errors="replace"))]
    (out / LOG).write_text("\n".join(log_parts)[-MAX_LOG_CHARS:], encoding="utf-8")
    result = parse_json_output(stdout)
    raw["result"] = redact_json(result) if result is not None else None
    raw["duration_s"] = round(duration, 3)
    message = "completed" if result is not None else "the CLI produced no JSON result"
    return finish(code, message, phase=mode)


# ----------------------------------------------------------------------------------- summarize
def build_summary(raw: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        raw = {
            "mode": env("BUGCLONE_MODE", "replay"),
            "exit_code": EXIT_INFRASTRUCTURE,
            "message": "the run step did not produce a result (install or setup failed)",
        }
    mode = str(raw.get("mode") or "replay")
    expect = expectation(mode, str(raw.get("expect") or env("BUGCLONE_EXPECT", "auto")))
    code = raw.get("exit_code")
    code = code if isinstance(code, int) and not isinstance(code, bool) else EXIT_INFRASTRUCTURE
    result = raw.get("result")
    verdict = find_key(result, "fix_verdict") if mode == "verify-fix" else None
    verdict = verdict or find_key(result, "verdict") or "UNKNOWN"
    reasons = find_key(result, "summary")
    return {
        "schema": "bugclone.github-action.summary.v1",
        "mode": mode,
        "expect": expect,
        "exit_code": code,
        "outcome": OUTCOMES.get(code, "unknown"),
        "expectation_met": expectation_met(mode, expect, code),
        "verdict": single_line(verdict, 100),
        "message": single_line(raw.get("message") or "", 500),
        "summary": single_line(reasons, 2000) if reasons else None,
        "capsule": single_line(raw.get("capsule") or "", 200) or None,
        "capsule_sha256": raw.get("capsule_sha256"),
        "duration_s": raw.get("duration_s"),
        "inspect": raw.get("inspect"),
        "result": raw.get("result"),
    }


def write_junit(path: Path, summary: dict[str, Any]) -> None:
    suite = ET.Element("testsuite", name="bugclone", tests="1")
    name = f"{summary['mode']} {summary.get('capsule') or 'capsule'}"
    case = ET.SubElement(
        suite, "testcase", classname=f"bugclone.{summary['mode']}", name=name, time=str(summary.get("duration_s") or 0)
    )
    detail = (
        f"verdict={summary['verdict']} outcome={summary['outcome']} exit_code={summary['exit_code']} "
        f"expect={summary['expect']}"
    )
    if summary["exit_code"] in ERROR_CODES or summary["outcome"] == "unknown":
        suite.set("errors", "1")
        suite.set("failures", "0")
        error = ET.SubElement(case, "error", message=summary["message"] or summary["outcome"], type=summary["outcome"])
        error.text = detail
    elif not summary["expectation_met"]:
        suite.set("errors", "0")
        suite.set("failures", "1")
        failure = ET.SubElement(
            case, "failure", message=f"expected {summary['expect']}, got {summary['outcome']}", type=summary["outcome"]
        )
        failure.text = detail + (f"\n{summary['summary']}" if summary.get("summary") else "")
    else:
        suite.set("errors", "0")
        suite.set("failures", "0")
    out = ET.SubElement(case, "system-out")
    out.text = detail
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


def cmd_summarize(args: argparse.Namespace) -> int:
    out = report_dir()
    raw_path = out / RAW_RESULT
    raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.is_file() else None
    summary = build_summary(raw)
    write_json(out / SUMMARY, summary)
    write_junit(out / JUNIT, summary)
    if raw_path.is_file():
        raw_path.unlink()  # summary.json carries the sanitized content
    set_outputs(
        {
            "verdict": summary["verdict"],
            "exit-code": summary["exit_code"],
            "outcome": summary["outcome"],
            "expectation-met": str(summary["expectation_met"]).lower(),
            "report-path": str(out / SUMMARY),
            "junit-path": str(out / JUNIT),
        }
    )
    status = "met" if summary["expectation_met"] else "NOT met"
    append_step_summary(
        "### BugClone verification\n\n"
        "| Field | Value |\n| --- | --- |\n"
        f"| Mode | {md(summary['mode'])} |\n"
        f"| Expectation | {md(summary['expect'])} ({status}) |\n"
        f"| Verdict | {md(summary['verdict'])} |\n"
        f"| Outcome | {md(summary['outcome'])} (exit code {summary['exit_code']}) |\n"
        f"| Capsule | {md(summary.get('capsule') or '-')} |\n"
        f"| Capsule SHA-256 | {md(summary.get('capsule_sha256') or '-')} |\n"
        f"| Message | {md(summary['message'])} |\n\n"
    )
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    path = report_dir() / SUMMARY
    if not path.is_file():
        notice("error", "BugClone produced no summary; treating the run as an infrastructure failure")
        return 1
    summary = json.loads(path.read_text(encoding="utf-8"))
    fail_on = env("BUGCLONE_FAIL_ON", "outcome") or "outcome"
    if summary.get("expectation_met"):
        print(f"BugClone expectation '{summary.get('expect')}' met: {summary.get('verdict')}")
        return 0
    message = (
        f"BugClone expectation '{summary.get('expect')}' not met: outcome {summary.get('outcome')} "
        f"(exit code {summary.get('exit_code')}), verdict {summary.get('verdict')}"
    )
    if fail_on == "never":
        notice("warning", message)
        return 0
    notice("error", message)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bugclone_action")
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install")
    install.add_argument("--venv")
    install.add_argument("--dry-run", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--cwd")
    sub.add_parser("summarize")
    sub.add_parser("gate")
    args = parser.parse_args(argv)
    handlers = {"install": cmd_install, "run": cmd_run, "summarize": cmd_summarize, "gate": cmd_gate}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
