# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_runner.sandbox_exec --plan /in/plan.json --context /in/context.json --out /out/receipt.json``

Runs inside the runner image. A receipt is *always* written: invalid input or any crash produces an
infrastructure-error receipt (exception class only, never payloads). ``--out -`` prints the receipt
between marker lines on stdout (used by Kubernetes Jobs, whose files are not retrievable).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.models.oracle import ExecutionReceipt
from bugclone_runner.constants import (
    CONTEXT_PATH,
    PLAN_PATH,
    RECEIPT_PATH,
    RECEIPT_STDOUT_BEGIN,
    RECEIPT_STDOUT_END,
)
from bugclone_runner.context import SandboxContext
from bugclone_runner.receipts import infra_error_receipt, utcnow
from bugclone_runner.sandbox_exec.executor import execute_plan

EXIT_OK = 0
EXIT_RECEIPT_WRITE_FAILED = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone_runner.sandbox_exec", description=__doc__)
    parser.add_argument("--plan", default=PLAN_PATH, help="ExecutablePlan JSON")
    parser.add_argument("--context", default=CONTEXT_PATH, help="SandboxContext JSON")
    parser.add_argument("--out", default=RECEIPT_PATH, help="receipt path, or '-' for stdout")
    return parser


def _read_json(path: str) -> object:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _total_actions(raw_plan: object) -> int:
    if not isinstance(raw_plan, dict):
        return 0
    return sum(len(raw_plan.get(k) or []) for k in ("setup", "actions", "observe") if isinstance(raw_plan.get(k), list))


def write_receipt(receipt: ExecutionReceipt, out: str) -> None:
    payload = receipt.model_dump_json()
    if out == "-":
        sys.stdout.write(f"{RECEIPT_STDOUT_BEGIN}\n{payload}\n{RECEIPT_STDOUT_END}\n")
        sys.stdout.flush()
        return
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, target)


async def run(plan_path: str, context_path: str) -> ExecutionReceipt:
    started = utcnow()
    raw_plan: object = None
    run_id = runtime_id = "unknown"
    candidate_hash: str | None = None
    try:
        raw_context = _read_json(context_path)
        context = SandboxContext.model_validate(raw_context)
    except (OSError, ValueError, ValidationError):
        return infra_error_receipt(run_id=run_id, runtime_id=runtime_id, errors=["invalid_context"], started_at=started)
    run_id, runtime_id, candidate_hash = context.run_id, context.runtime_id, context.candidate_hash
    try:
        raw_plan = _read_json(plan_path)
        plan = ExecutablePlan.model_validate(raw_plan)
    except (OSError, ValueError, ValidationError):
        return infra_error_receipt(
            run_id=run_id,
            runtime_id=runtime_id,
            candidate_hash=candidate_hash,
            errors=["invalid_plan"],
            started_at=started,
            total_actions=_total_actions(raw_plan),
        )
    try:
        return await execute_plan(plan, context)
    except Exception as exc:
        return infra_error_receipt(
            run_id=run_id,
            runtime_id=runtime_id,
            candidate_hash=candidate_hash,
            errors=[f"runner_crash:{type(exc).__name__}"],
            started_at=started,
            total_actions=_total_actions(raw_plan),
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        receipt = asyncio.run(run(args.plan, args.context))
    except BaseException as exc:
        receipt = infra_error_receipt(
            run_id="unknown",
            runtime_id="unknown",
            errors=[f"runner_crash:{type(exc).__name__}"],
            cancelled=isinstance(exc, KeyboardInterrupt | asyncio.CancelledError),
        )
    try:
        write_receipt(receipt, args.out)
    except OSError:
        sys.stderr.write("bugclone sandbox executor: receipt could not be written\n")
        return EXIT_RECEIPT_WRITE_FAILED
    return EXIT_OK
