#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Demo (Master §19.8): autonomous discovery of an unknown bug that ends in a verified, signed capsule.

One command runs the whole chain through the product (``just demo-discovery``)::

    python scripts/demo/discovery_demo.py all --out build/demo-discovery --yes --approve-build-egress

``run`` drives the control-plane API (in-process by default, or a running stack with ``--api-url``) and
the orchestrator worker with its real Docker sandbox through ``bugclone_sdk``:

1. build the two-commit repository of the fictional ``warehouse-crm`` app (``setup_demo_repos.py``:
   bugged commit without the fix patches, fixed commit with them) and register both revisions. The
   in-process API takes them as local ``git_revision`` paths (loopback, local mode); against a running
   stack (``--api-url``) each revision is uploaded as a ``git archive`` snapshot (role
   ``source_snapshot``), scanned by the API and registered as a ``workspace_snapshot`` source, so the
   campaign and its finding are visible in that stack's web UI;
2. register the app's approved business invariants (``allocation <= order quantity``, ``shipped <=
   order quantity``) and start a discovery campaign of the locked DiscoveryBench scenario
   ``wh-allocation--model-based-s1`` on the bugged revision. The campaign is not told which defect is
   planted, where it is or how to trigger it: it explores the REST contract with a deterministic
   model-based strategy and checks the approved rules after every step;
3. the campaign hands its strict candidate off to a ``DISCOVERY_VERIFY`` run; only the deterministic
   oracle and the verification gate (fresh replays plus a negative control) can make the finding
   ``VERIFIED_DEFECT``, and the finding then names the capsule that run packaged;
4. negative control: the identical campaign (same spec, seed and rules) on the fixed revision must end
   without any ``VERIFIED_DEFECT``;
5. the verified finding's capsule export is approved, the ``.bcz`` is downloaded and its Ed25519
   signature checked with ``bugclone capsule verify`` against the deployment's signing key and the
   manifest hash the API recorded;
6. the capsule, the public key, the two source snapshots and ``discovery-summary.json`` are written to
   ``--out``.

``replay`` needs only that directory (CI runs it on another, fresh runner): it verifies the signature
again and replays the capsule with ``python -m bugclone_orchestrator replay`` (no API, no model) on the
bugged snapshot, which must give ``VERIFIED_REPRODUCTION`` with a passing negative control, then checks
the capsule against the fixed snapshot with ``verify-fix``, which must give ``VERIFIED_ON_PATCH`` while
the bugged baseline still fails. ``all`` runs both with separate homes.

Approvals (the rules, the campaign, its launch plans, the image build egress, the capsule export) are
human decisions: they are approved only with ``--yes`` (and ``--approve-build-egress`` for the image
build), otherwise the demo stops BLOCKED. Ground truth (which defect is planted) is read only after the
campaign, to report which planted defect the verified finding matches. Only synthetic data is used;
tokens are never printed.

Exit codes: 0 verified end to end; 1 a check failed; 2 blocked (missing prerequisite or approval).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIO = "wh-allocation--model-based-s1"
SUITE = "discovery-bench"
DEFAULT_ENGINE_IMAGE = "bugclone/engine:dev"
PROJECT_PREFIX = "demo-discovery"

SUMMARY_FILE = "discovery-summary.json"
REPLAY_FILE = "replay-summary.json"
CAPSULE_FILE = "capsule.bcz"
PUBLIC_KEY_FILE = "capsule-signing-key.pub.pem"
BUGGED_TAR = "source-bugged.tar"
FIXED_TAR = "source-fixed.tar"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2

#: Campaign ends that answer a scenario: a budgeted campaign that spent its budget has explored.
ANSWERED = ("COMPLETED", "BUDGET_EXHAUSTED")


class Blocked(Exception):
    def __init__(self, reason: str, remediation: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remediation = remediation


# ------------------------------------------------------------------------------------- evaluation
def evaluate_discovery(summary: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """The verified finding the demo stands on, and every reason the discovery part does not pass.

    The verdict is read from the product, never decided here: a finding counts only when the API
    reports it ``VERIFIED_DEFECT``, its reproduction run's verification summary (the verification gate)
    says ``VERIFIED_REPRODUCTION`` with a passing negative control, it names its capsule, and its rule
    belongs to a planted defect (ground truth, read after the campaign).
    """
    problems: list[str] = []
    campaign_status = str((summary.get("campaign") or {}).get("status"))
    if campaign_status not in ANSWERED:
        problems.append(f"campaign ended {campaign_status}, not {' or '.join(ANSWERED)}")
    planted = set(summary.get("planted_invariants") or [])
    chosen: dict[str, Any] | None = None
    verified = [f for f in summary.get("findings") or [] if f.get("status") == "VERIFIED_DEFECT"]
    if not verified:
        statuses = sorted({str(f.get("status")) for f in summary.get("findings") or []}) or ["no findings"]
        problems.append(f"no finding reached VERIFIED_DEFECT ({', '.join(statuses)})")
    rejected: list[str] = []
    for finding in verified:
        gate = finding.get("verification") or {}
        why: list[str] = []
        if finding.get("invariant_id") not in planted:
            why.append(f"rule {finding.get('invariant_id')} belongs to no planted defect")
        if gate.get("verdict") != "VERIFIED_REPRODUCTION":
            why.append(f"verification gate verdict {gate.get('verdict')}")
        if gate.get("negative_control") != "PASS":
            why.append(f"negative control {gate.get('negative_control')}")
        if not finding.get("capsule_id"):
            why.append("no capsule")
        if why:
            rejected.append(f"finding {finding.get('id')}: {', '.join(why)}")
        elif chosen is None:
            chosen = finding
    if verified and chosen is None:
        problems.extend(rejected)
    negative = summary.get("negative_campaign") or {}
    if str(negative.get("status")) not in ANSWERED:
        problems.append(
            f"the fixed revision campaign ended {negative.get('status')}, so the negative control is missing"
        )
    if int(negative.get("verified_findings") or 0) > 0:
        problems.append(f"the fixed revision campaign reported {negative.get('verified_findings')} VERIFIED_DEFECT")
    return chosen, problems


def evaluate_replay(replay: dict[str, Any], fix: dict[str, Any]) -> list[str]:
    """Every reason the fresh-host offline replay does not pass (verdicts as the replay tools report them)."""
    problems: list[str] = []
    if replay.get("signature_verified") is not True:
        problems.append(f"capsule signature not verified ({replay.get('signature_verified')})")
    if replay.get("status") != "COMPLETED" or replay.get("verdict") != "VERIFIED_REPRODUCTION":
        problems.append(
            f"offline replay ended {replay.get('status')} / {replay.get('verdict')}, not VERIFIED_REPRODUCTION"
            + (f": {replay.get('message')}" if replay.get("message") else "")
        )
    control = (replay.get("verification") or {}).get("negative_control")
    if control != "PASS":
        problems.append(f"offline replay negative control {control}")
    if fix.get("status") != "COMPLETED" or fix.get("verdict") != "VERIFIED_ON_PATCH":
        problems.append(
            f"the capsule on the fixed revision gave {fix.get('status')} / {fix.get('verdict')}, not VERIFIED_ON_PATCH"
            + (f": {fix.get('message')}" if fix.get("message") else "")
        )
    if fix.get("baseline_still_fails") is not True:
        problems.append("the bugged baseline did not fail during the fix check")
    return problems


# ------------------------------------------------------------------------------------- scenario
def scenario_input(scenario_id: str, *, run_label: str, seed: int) -> Any:
    """The locked DiscoveryBench scenario as the benchmark would run it (spec, seed, approved rules)."""
    from bugclone_bench.inputs import build_scenario_input
    from bugclone_bench.loader import find_suite

    loaded = find_suite(SUITE)
    for scenario in loaded.suite.expand():
        if scenario.id == scenario_id:
            return build_scenario_input(
                scenario, loaded.suite, suite_dir=loaded.directory, run_label=run_label, seed=seed
            )
    raise Blocked(f"unknown discovery scenario {scenario_id!r}", f"use a scenario id of the {SUITE} suite")


def fixed_revision_control(item: Any) -> Any:
    """The same scenario (spec, seed, rules) on the fixed revision: no defect is planted there."""
    from bugclone_bench.suite import DiscoveryLabel, Revision

    scenario = item.scenario
    truth = scenario.truth.model_copy(update={"planted_defects": [], "expected_statuses": []})
    control = scenario.model_copy(
        update={
            "id": f"{scenario.id}--fixed-control",
            "revision": Revision.FIXED,
            "label": DiscoveryLabel.CLEAN,
            "truth": truth,
        }
    )
    return type(item)(
        scenario=control,
        suite_id=item.suite_id,
        invariants=list(item.invariants),
        planted=[],
        run_label=item.run_label,
        seed=item.seed,
        defect_classes={},
    )


def planted_invariants(item: Any) -> list[str]:
    return sorted({rule for defect in item.planted for rule in defect.invariant_ids})


# ------------------------------------------------------------------------------------- helpers
def _say(text: str) -> None:
    print(text, flush=True)


def _engine_env() -> dict[str, str]:
    env = dict(os.environ)
    if not env.get("BUGCLONE_ENGINE_BIN") and not env.get("BUGCLONE_ENGINE_IMAGE"):
        env["BUGCLONE_ENGINE_IMAGE"] = DEFAULT_ENGINE_IMAGE
    env.setdefault("NO_COLOR", "1")
    return env


def _json_tool(argv: Sequence[str], *, timeout: float) -> dict[str, Any]:
    """Run a tool that prints one JSON object on stdout; a non-zero exit is returned with the JSON."""
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_engine_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "FAILED", "message": f"did not finish within {int(timeout)} s"}
    text = proc.stdout.strip()
    data: Any = None
    for candidate in (text, text.splitlines()[-1] if text else ""):
        try:
            data = json.loads(candidate)
            break
        except ValueError:
            continue
    if not isinstance(data, dict):
        tail = " | ".join((proc.stderr or proc.stdout).strip().splitlines()[-6:])
        return {"status": "FAILED", "message": f"exit {proc.returncode} without a JSON result: {tail}"}
    data["exit_code"] = proc.returncode
    return data


def _git_archive(repo: str, commit: str, out: Path) -> None:
    git = shutil.which("git")
    if git is None:
        raise Blocked("git is not installed", "install git")
    subprocess.run([git, "-C", repo, "archive", "--format=tar", "-o", str(out), commit], check=True, timeout=120)


def _extract(tar_path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=False)
    with tarfile.open(tar_path, mode="r:") as tar:
        tar.extractall(dest, filter="data")
    return dest


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8", newline="\n")


def _value(value: object) -> object:
    return getattr(value, "value", value)


# ------------------------------------------------------------------------------------- run
async def _finding_details(client: Any, finding_id: str) -> dict[str, Any]:
    finding = await client.get_finding(finding_id)
    out: dict[str, Any] = {
        "id": finding.id,
        "invariant_id": finding.invariant_id,
        "status": _value(finding.status),
        "confidence": finding.confidence,
        "severity": finding.severity,
        "occurrences": finding.occurrence_count,
        "case_id": finding.case_id,
        "capsule_id": finding.capsule_id,
        "reproduction_run_id": finding.reproduction_run_id,
        "actions": len(finding.actions),
        "verification": None,
    }
    if finding.reproduction_run_id:
        report = await client.get_report(finding.reproduction_run_id)
        gate = report.verification
        out["verification"] = {
            "run_status": _value(report.status),
            "verdict": _value(gate.verdict),
            "matched_replays": gate.matched_replays,
            "total_replays": gate.total_replays,
            "negative_control": gate.negative_control,
            "reasons": list(gate.reasons)[:10],
        }
    return out


def _campaign_block(result: Any) -> dict[str, Any]:
    return {
        "id": result.campaign_id,
        "status": result.campaign_status,
        "result": _value(result.status),
        "stop_reason": result.stop_reason,
        "error": result.error,
        "blocked_reason": result.blocked_reason,
        "remediation": result.remediation,
        "actions": result.actions,
        "episodes": result.episodes,
        "wall_s": result.wall_s,
        "time_to_first_verified_s": result.time_to_first_verified_s,
        "model_calls": result.model_calls,
        "server_replay": {"attempted": result.replay_attempted, "verified": result.replay_success},
    }


async def _export_capsule(inner: Any, capsule_id: str, out: Path) -> dict[str, Any]:
    """Approve the capsule's EXPORT_CAPSULE request (operator, --yes) and download the archive."""
    client = inner.client
    deadline = time.monotonic() + 600
    capsule = await client.get_capsule(capsule_id)
    while not capsule.artifact_id or capsule.pending_approval_id:
        if capsule.revoked or _value(capsule.verification_state) == "BLOCKED":
            raise RuntimeError(f"the product refused the capsule export ({_value(capsule.verification_state)})")
        if capsule.pending_approval_id:
            await inner._approve(capsule.pending_approval_id)  # bound to the reviewed scope hash
            if capsule.artifact_id:
                break
        if time.monotonic() > deadline:
            raise RuntimeError("the capsule archive was not ready within 600 s")
        await anyio.sleep(2)
        capsule = await client.get_capsule(capsule_id)
    path = await client.download_artifact_to(capsule.artifact_id, out / CAPSULE_FILE, overwrite=True)
    key = await client.get_signing_key()
    (out / PUBLIC_KEY_FILE).write_text(key.public_key_pem, encoding="utf-8", newline="\n")
    return {
        "id": capsule.id,
        "manifest_hash": capsule.manifest_hash,
        "variant": _value(capsule.variant),
        "file": Path(path).name,
        "bytes": (await anyio.Path(path).stat()).st_size,
        "signing_key_id": key.key_id,
    }


def _verify_capsule_file(out: Path, manifest_hash: str | None) -> dict[str, Any]:
    argv = [sys.executable, "-m", "bugclone_cli", "capsule", "verify", str(out / CAPSULE_FILE), "--json"]
    argv += ["--public-key", str(out / PUBLIC_KEY_FILE), "--require-signature"]
    if manifest_hash:
        argv += ["--manifest-hash", manifest_hash]
    return _json_tool(argv, timeout=300)


def _make_backend(args: argparse.Namespace, home: Path) -> Any:
    from bugclone_bench.backends.stack import BENCH_APPROVAL_TYPES, SdkBackend, StackOptions
    from bugclone_domain.enums import ApprovalType

    options = StackOptions(
        approve=args.yes,
        case_timeout_s=args.case_timeout,
        campaign_timeout_s=args.campaign_timeout,
        demo_home=home / "demo-repos",
        demo_builder="script",  # the bugged commit carries no fix patch (setup_demo_repos.py)
        work_dir=home / "work",
        project_prefix=PROJECT_PREFIX,
    )
    if args.approve_build_egress:
        options.approval_types = BENCH_APPROVAL_TYPES | {ApprovalType.ENABLE_DEPENDENCY_EGRESS}
    if args.api_url:
        from bugclone_sdk import BugCloneClient

        # A stack API refuses local repository paths from a non-loopback client (its container sees the
        # host as another address): upload the revisions as scanned workspace snapshots instead.
        options.upload_snapshots = True
        return SdkBackend(BugCloneClient(args.api_url), options)
    from bugclone_bench.backends.inprocess import InProcessBackend

    return InProcessBackend(options, home=home / "bugclone-home", worker_concurrency=2)


async def run_discovery(args: argparse.Namespace) -> int:
    from bugclone_bench.backends.base import BenchBlocked
    from bugclone_bench.suite import Revision

    out: Path = args.out
    home = Path(args.home) if args.home else Path(tempfile.mkdtemp(prefix="bcdisc-"))
    label = f"demo-{time.strftime('%Y%m%d%H%M%S')}"
    item = scenario_input(args.scenario, run_label=label, seed=args.seed)
    control = fixed_revision_control(item)
    summary: dict[str, Any] = {
        "schema": "bugclone.demo-discovery.v1",
        "scenario": item.scenario.id,
        "app": item.scenario.app,
        "strategies": [_value(s) for s in item.scenario.spec.strategies],
        "seed": item.scenario.spec.seed,
        "rules": [i.invariant_id for i in item.invariants],
        "backend": "api" if args.api_url else "in-process",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    os.environ.update({k: v for k, v in _engine_env().items() if k == "BUGCLONE_ENGINE_IMAGE"})
    backend = _make_backend(args, home)
    started = time.monotonic()
    try:
        await backend.open()
        inner = getattr(backend, "_inner", backend)
        _say(f"[1/5] discovery campaign {item.scenario.id} on the bugged revision (no hint of the defect)")
        result = await backend.run_scenario(item)
        summary["campaign"] = _campaign_block(result)
        summary["project_id"] = getattr(inner, "_projects", {}).get(item.scenario.app)
        if result.blocked_reason:
            raise Blocked(result.blocked_reason, result.remediation or "")
        summary["findings"] = [await _finding_details(inner.client, f.finding_id) for f in result.findings]
        for f in summary["findings"]:
            gate = f["verification"] or {}
            _say(
                f"      finding {f['id']}: {f['invariant_id']} {f['status']} ({f['confidence']}); "
                f"gate {gate.get('verdict')} {gate.get('matched_replays')}/{gate.get('total_replays')}, "
                f"negative control {gate.get('negative_control')}; capsule {f['capsule_id'] or '-'}"
            )
        _say("[2/5] negative control: the same campaign on the fixed revision")
        negative = await backend.run_scenario(control)
        if negative.blocked_reason:
            raise Blocked(negative.blocked_reason, negative.remediation or "")
        summary["negative_campaign"] = _campaign_block(negative) | {
            "verified_findings": sum(1 for f in negative.findings if _value(f.status) == "VERIFIED_DEFECT"),
            "findings": sorted(f"{f.invariant_id}:{_value(f.status)}" for f in negative.findings),
        }
        _say(
            f"      {negative.campaign_status}: {summary['negative_campaign']['verified_findings']} VERIFIED_DEFECT, "
            f"{len(negative.findings)} finding(s)"
        )
        # Ground truth is read only now, to name the planted defect the verified finding matches.
        summary["planted_defects"] = [d.id for d in item.planted]
        summary["planted_invariants"] = planted_invariants(item)
        chosen, problems = evaluate_discovery(summary)
        if chosen is not None:
            summary["verified_finding"] = chosen["id"]
            _say(f"[3/5] export the capsule {chosen['capsule_id']} of finding {chosen['id']}")
            summary["capsule"] = await _export_capsule(inner, chosen["capsule_id"], out)
            check = _verify_capsule_file(out, summary["capsule"]["manifest_hash"])
            summary["capsule"]["verify"] = {
                k: check.get(k) for k in ("valid", "signed", "signature_verified", "verdict", "exit_code", "message")
            }
            if check.get("exit_code") != 0 or check.get("signature_verified") is not True:
                problems.append(
                    f"bugclone capsule verify did not accept the signed capsule: {summary['capsule']['verify']}"
                )
            repo = inner.demo_repo(item.scenario.app)
            _git_archive(repo.path, repo.commit(Revision.BUGGED), out / BUGGED_TAR)
            _git_archive(repo.path, repo.commit(Revision.FIXED), out / FIXED_TAR)
            summary["sources"] = {"bugged": repo.commit(Revision.BUGGED), "fixed": repo.commit(Revision.FIXED)}
        summary["problems"] = problems
        summary["result"] = "VERIFIED" if not problems else "FAILED"
    except (Blocked, BenchBlocked) as exc:
        summary.update(result="BLOCKED", problems=[exc.reason], remediation=exc.remediation)
    except Exception as exc:  # a failed step is reported in the summary, never hidden
        summary.update(result="FAILED", problems=[f"demo step failed: {exc.__class__.__name__}: {exc}"])
    finally:
        summary["seconds"] = round(time.monotonic() - started, 1)
        logs = home / "bugclone-home" / "logs"
        if logs.is_dir():
            shutil.copytree(logs, out / "logs", dirs_exist_ok=True)
        await backend.close()
        _write_json(out / SUMMARY_FILE, summary)
        if not args.home:
            shutil.rmtree(home, ignore_errors=True)
    _say(f"[4/5] discovery result: {summary['result']}" + "".join(f"\n      - {p}" for p in summary["problems"]))
    if summary["result"] == "BLOCKED":
        _say(f"      remediation: {summary.get('remediation')}")
        return EXIT_BLOCKED
    return EXIT_OK if summary["result"] == "VERIFIED" else EXIT_FAILED


# ------------------------------------------------------------------------------------- replay
def run_replay(args: argparse.Namespace) -> int:
    out: Path = args.out
    summary_path = out / SUMMARY_FILE
    if not summary_path.is_file() or not (out / CAPSULE_FILE).is_file():
        _say(f"BLOCKED: {out} holds no {SUMMARY_FILE} and {CAPSULE_FILE}; run `discovery_demo.py run` first")
        return EXIT_BLOCKED
    discovery = json.loads(summary_path.read_text(encoding="utf-8"))
    manifest_hash = (discovery.get("capsule") or {}).get("manifest_hash")
    scratch = Path(tempfile.mkdtemp(prefix="bcrep-"))
    home = scratch / "home"  # a fresh BugClone home: no API, no database, no model
    try:
        bugged = _extract(out / BUGGED_TAR, scratch / "bugged")
        fixed = _extract(out / FIXED_TAR, scratch / "fixed")
        common = ["--home", str(home), "--public-key", str(out / PUBLIC_KEY_FILE), "--require-signature", "--json"]
        if manifest_hash:
            common += ["--expected-manifest-hash", manifest_hash]
        if args.approve_build_egress:
            common.append("--allow-dependency-egress")
        orch = [sys.executable, "-m", "bugclone_orchestrator"]
        _say("[5/5] offline replay of the capsule in a fresh home (no API, no model)")
        replay = _json_tool([*orch, "replay", str(out / CAPSULE_FILE), "--source", str(bugged), *common], timeout=1800)
        _say(
            f"      replay: {replay.get('status')} / {replay.get('verdict')}, "
            f"signature {replay.get('signature_verified')}"
        )
        fix = _json_tool(
            [
                *orch,
                "verify-fix",
                str(out / CAPSULE_FILE),
                "--source",
                str(fixed),
                "--baseline-source",
                str(bugged),
                *common,
            ],
            timeout=1800,
        )
        _say(f"      fixed revision: {fix.get('status')} / {fix.get('verdict')}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    problems = evaluate_replay(replay, fix)
    keep = (
        "status",
        "verdict",
        "signature_verified",
        "source",
        "source_verified",
        "capsule_id",
        "manifest_hash",
        "matches_capsule",
        "repetitions",
        "verification",
        "error_code",
        "message",
        "remediation",
        "duration_ms",
        "exit_code",
        "baseline_still_fails",
        "limitations",
    )
    result = {
        "schema": "bugclone.demo-discovery-replay.v1",
        "host": {"platform": sys.platform, "python": sys.version.split()[0]},
        "replay": {k: replay.get(k) for k in keep if k in replay},
        "fix_check": {k: fix.get(k) for k in keep if k in fix},
        "problems": problems,
        "result": "VERIFIED" if not problems else "FAILED",
    }
    _write_json(out / REPLAY_FILE, result)
    _say(f"      replay result: {result['result']}" + "".join(f"\n      - {p}" for p in problems))
    return EXIT_OK if not problems else EXIT_FAILED


# ------------------------------------------------------------------------------------- cli
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("run", "discovery campaign, hand-off, verification, negative control and signed capsule export"),
        ("replay", "offline replay of the exported capsule in a fresh home (another host in CI)"),
        ("all", "run, then replay"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--out", type=Path, default=REPO_ROOT / "build" / "demo-discovery", help="output directory")
        cmd.add_argument(
            "--approve-build-egress",
            action="store_true",
            help="approve network access for building the demo app image (build step only)",
        )
        if name != "replay":
            cmd.add_argument("--yes", action="store_true", help="approve the demo's own approval requests as operator")
            cmd.add_argument("--api-url", help="a running BugClone API instead of the in-process one")
            cmd.add_argument("--home", help="scratch directory for the in-process home and demo repositories")
            cmd.add_argument("--scenario", default=DEFAULT_SCENARIO, help="DiscoveryBench scenario id")
            cmd.add_argument("--seed", type=int, default=1, help="idempotency seed of this demo run")
            cmd.add_argument("--campaign-timeout", type=float, default=2400.0)
            cmd.add_argument("--case-timeout", type=float, default=1800.0)
    return parser


def _prepare_out(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for stale in (SUMMARY_FILE, REPLAY_FILE, CAPSULE_FILE, PUBLIC_KEY_FILE, BUGGED_TAR, FIXED_TAR):
        (out / stale).unlink(missing_ok=True)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    args = _parser().parse_args(argv)
    args.out = Path(args.out).resolve()  # git archive runs with -C <repo>: never a relative path
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command in ("run", "all"):
        _prepare_out(args.out)
        code = anyio.run(run_discovery, args)
        if code != EXIT_OK or args.command == "run":
            return code
    return run_replay(args)


if __name__ == "__main__":
    sys.exit(main())
