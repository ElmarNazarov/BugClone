# SPDX-License-Identifier: Apache-2.0
"""Export one capsule variant of a completed demo run from the running stack (Master §17, FR-36, T-17).

Usage::

    uv run python scripts/dev/export_capsule_variant.py --summary-json build/demo/summary.json \
        --variant SOURCE_INCLUDED --out build/capsules/source-included.bcz --yes [--public-key-out FILE]

``scripts/demo/run_demo.py --summary-json`` names the demo project and the verified run. The run's own
capsule is a ``SOURCE_REFERENCE`` capsule; this script requests the variant asked for, prints every
approval scope before deciding it and downloads the signed ``.bcz``. A ``SOURCE_INCLUDED`` capsule needs
the project policy ``allow_private_source_export``: the script enables it only on the synthetic demo
project named in the summary, and only with ``--yes`` (the operator's decision, as in ``just demo --yes``).

Prints a JSON object (variant, capsule id, manifest hash, path) on stdout. Exit status: 0 on success,
1 when the capsule cannot be built or exported, 2 when the stack is unreachable or a decision is missing.
Tokens are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from bugclone_domain.enums import ApprovalStatus, CapsuleVariant, CapsuleVerificationState
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import ProjectPatch
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_sdk import BugCloneAPIError, BugCloneClient
from bugclone_sdk.errors import ApprovalRequired

EXIT_OK, EXIT_FAILED, EXIT_BLOCKED = 0, 1, 2


class ExportError(Exception):
    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.code = code


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


async def _approve(client: BugCloneClient, approval_id: str, *, yes: bool) -> None:
    approval = await client.get_approval(approval_id)
    scope = approval.scope
    _log(f"approval requested: {approval.approval_type.value} ({approval.id})")
    _log(f"  action:          {scope.action}")
    _log(f"  approved object: {scope.spec_hash}")
    _log(f"  scope hash:      {approval.scope_hash}")
    if approval.status == ApprovalStatus.APPROVED:
        return
    if approval.status != ApprovalStatus.PENDING:
        raise ExportError(f"approval {approval.id} is {approval.status.value}", EXIT_BLOCKED)
    if not yes:
        raise ExportError(f"approval {approval.id} needs a human decision: pass --yes to approve it", EXIT_BLOCKED)
    _log("  decision:        APPROVE (operator approval given with --yes for exactly this scope)")
    await client.decide_approval(
        approval.id,
        ApprovalDecision(decision="approve", reviewed_scope_hash=approval.scope_hash, comment="export_capsule_variant"),
    )


async def _allow_source_export(client: BugCloneClient, project_id: str, *, yes: bool) -> None:
    project = await client.get_project(project_id)
    if project.policy.allow_private_source_export:
        return
    if not yes:
        raise ExportError("a SOURCE_INCLUDED capsule needs allow_private_source_export: pass --yes", EXIT_BLOCKED)
    _log(f"enabling allow_private_source_export on the synthetic demo project {project_id} (--yes)")
    policy = project.policy.model_copy(update={"allow_private_source_export": True})
    await client.update_project(project_id, ProjectPatch(policy=policy), version=project.version)


async def _download(client: BugCloneClient, artifact_id: str, out: Path, *, yes: bool) -> None:
    """Download the capsule; the server asks for the EXPORT_CAPSULE approval of a capsule at download time
    when its build needed none, so a named approval is reviewed (only with ``--yes``) and the download retried."""
    for _ in range(3):
        try:
            await client.download_artifact_to(artifact_id, out, overwrite=True)
            return
        except ApprovalRequired as exc:
            if not exc.approval_id:
                raise ExportError("the download needs an approval the server did not name", EXIT_BLOCKED) from exc
            await _approve(client, exc.approval_id, yes=yes)
    raise ExportError("the capsule download still needs an approval after it was decided", EXIT_BLOCKED)


async def export(
    client: BugCloneClient, summary: dict[str, Any], variant: CapsuleVariant, out: Path, *, yes: bool, budget_s: float
) -> dict[str, Any]:
    project_id, run_id = str(summary.get("project_id") or ""), str(summary.get("run_id") or "")
    if not project_id or not run_id:
        raise ExportError("the summary names no project_id/run_id (run run_demo.py with --summary-json)", EXIT_BLOCKED)
    if variant == CapsuleVariant.SOURCE_INCLUDED:
        await _allow_source_export(client, project_id, yes=yes)
    key = new_id()
    try:
        capsule = await client.request_capsule(run_id, variant=variant, idempotency_key=key)
    except ApprovalRequired as exc:
        if not exc.approval_id:
            raise ExportError("the capsule request needs an approval the server did not name", EXIT_BLOCKED) from exc
        await _approve(client, exc.approval_id, yes=yes)
        capsule = await client.request_capsule(run_id, variant=variant, idempotency_key=key)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget_s
    while not capsule.artifact_id:
        if loop.time() > deadline:
            raise ExportError(f"capsule {capsule.id} was not exported within {budget_s:.0f} s")
        capsule = await client.wait_for_capsule(capsule.id, timeout=max(1.0, deadline - loop.time()))
        if capsule.revoked or capsule.verification_state == CapsuleVerificationState.BLOCKED:
            raise ExportError(
                f"capsule {capsule.id} is {capsule.verification_state.value} "
                f"(export gate {capsule.export_gate.value}, revoked {capsule.revoked})"
            )
        if capsule.pending_approval_id and not capsule.artifact_id:
            await _approve(client, capsule.pending_approval_id, yes=yes)
            await asyncio.sleep(2)
            capsule = await client.get_capsule(capsule.id)
    if capsule.variant != variant:
        raise ExportError(f"the server built a {capsule.variant.value} capsule instead of {variant.value}")
    await _download(client, capsule.artifact_id, out, yes=yes)
    return {
        "variant": capsule.variant.value,
        "capsule_id": capsule.id,
        "manifest_hash": capsule.manifest_hash,
        "path": str(out),
        "bytes": await asyncio.to_thread(lambda: out.stat().st_size),
    }


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    summary = json.loads(args.summary_json.read_text(encoding="utf-8"))
    api_url = args.api_url or summary.get("api_url")
    if not api_url:
        raise ExportError("no API URL: pass --api-url", EXIT_BLOCKED)
    try:
        client = BugCloneClient(api_url, home=args.home)
    except BugCloneAPIError as exc:
        raise ExportError(str(exc), EXIT_BLOCKED) from None
    async with client:
        result = await export(
            client, summary, CapsuleVariant(args.variant), args.out, yes=args.yes, budget_s=args.timeout
        )
        if args.public_key_out is not None:
            key = await client.get_signing_key()
            args.public_key_out.parent.mkdir(parents=True, exist_ok=True)
            args.public_key_out.write_text(key.public_key_pem, encoding="utf-8", newline="\n")
            result["public_key"] = str(args.public_key_out)
            result["key_id"] = key.key_id
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--summary-json", type=Path, required=True, help="summary written by run_demo.py")
    parser.add_argument("--variant", choices=[v.value for v in CapsuleVariant], required=True)
    parser.add_argument("--out", type=Path, required=True, help="where the .bcz goes")
    parser.add_argument("--api-url", help="API origin (default: the summary's api_url)")
    parser.add_argument("--home", type=Path, help="BugClone home with the token (default BUGCLONE_HOME)")
    parser.add_argument("--public-key-out", type=Path, help="also save the deployment's public signing key (PEM)")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--yes", action="store_true", help="approve the printed scopes as the operator")
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(_main(args))
    except ExportError as exc:
        print(f"{'BLOCKED' if exc.code == EXIT_BLOCKED else 'FAILED'}: {exc}", file=sys.stderr)
        return exc.code
    except BugCloneAPIError as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(json.dumps(result, indent=2, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
