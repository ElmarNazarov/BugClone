# SPDX-License-Identifier: Apache-2.0
"""Review-only fix proposals (FP-17).

A model role proposes a unified diff for files that the analysis already anchored with verified
code references. The diff is validated (only those files, no creations/deletions/binary/mode
changes, bounded size) and checked with ``git apply --check`` on a throw-away copy of the touched
files. It is NEVER applied to the source snapshot; opening a PR needs separate human approval.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field

from bugclone_analysis.codeindex import CodeIndex
from bugclone_analysis.injection import detect_injection
from bugclone_analysis.roles import FIX_PROMPT, FIX_SCHEMA, run_role
from bugclone_domain.ids import new_id
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.evidence import AnalysisResult, CodeReference
from bugclone_domain.models.llm import BudgetLease
from bugclone_domain.models.oracle import HttpRequestSpec, TestPlan
from bugclone_llm import StructuredCaller

MAX_DIFF_BYTES = 20_000
GIT_TIMEOUT_S = 30
_HEADER_RE = re.compile(r"^(---|\+\+\+) (\S+)")
_FORBIDDEN_RE = re.compile(
    r"^(GIT binary patch|Binary files |new file mode|deleted file mode|old mode|new mode|rename from|rename to|"
    r"copy from|copy to|similarity index)",
    re.MULTILINE,
)


class FixApplyCheck(StrictModel):
    """Result of ``git apply --check`` on a temporary copy (never on the source snapshot)."""

    ran: bool
    ok: bool
    tool: str = "git apply --check"
    detail: str = Field(default="", max_length=500)


class FixProposal(StrictModel):
    """Local contract (see README "Contract gaps"); maps onto the API's FixProposalOut."""

    id: str
    case_id: str
    run_id: str | None = None
    status: Literal["PROPOSED", "NEEDS_INPUT", "REJECTED"]
    diff: str | None = Field(default=None, max_length=MAX_DIFF_BYTES)
    diff_sha256: str | None = None
    files: list[str] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list)
    code_refs: list[CodeReference] = Field(default_factory=list)
    apply_check: FixApplyCheck | None = None
    provider: str | None = None
    model: str | None = None
    prompt_version: str = FIX_PROMPT
    requires_approval_for_pr: Literal[True] = True
    auto_applied: Literal[False] = False
    warnings: list[str] = Field(default_factory=list)


def _proposal(case: CaseSpec, status: str, rationale: str, **extra: object) -> FixProposal:
    return FixProposal(id=f"fix-{new_id()}", case_id=case.case_id, status=status, rationale=rationale[:2000], **extra)  # type: ignore[arg-type]


def _context_refs(
    index: CodeIndex, analysis: AnalysisResult | None, plan: TestPlan | None, max_files: int
) -> tuple[list[CodeReference], list[str]]:
    refs: list[CodeReference] = []
    warnings: list[str] = []
    if analysis is not None:
        for ref in analysis.code_refs:
            checked = index.verify(ref)
            if checked.verified:
                refs.append(checked)
            else:
                warnings.append(f"code reference {ref.path}:{ref.line} no longer verifies and was ignored")
    if plan is not None:
        requests: list[HttpRequestSpec] = list(plan.oracle.requests.values())
        for spec in requests:
            if spec.method == "GET":
                continue
            for route in index.find_routes(spec.method, spec.path)[:2]:
                ref = index.route_reference(route)
                if ref is not None:
                    refs.append(ref)
        for marker in plan.oracle.reference_failure.stable_markers[:3]:
            refs.extend(index.search(marker, limit=2))
    files: list[str] = []
    ordered: list[CodeReference] = []
    for ref in refs:
        if ref.path not in files and len(files) < max_files:
            files.append(ref.path)
        if ref.path in files and ref not in ordered:
            ordered.append(ref)
    return ordered, warnings


def validate_diff(diff: str, allowed_files: set[str]) -> tuple[list[str], str | None]:
    """Return (touched files, problem) - problem is None when the diff is acceptable."""
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        return [], "diff exceeds the size limit"
    if _FORBIDDEN_RE.search(diff):
        return [], "diff creates, deletes, renames or changes modes/binary files"
    touched: list[str] = []
    headers = [m.groups() for m in (_HEADER_RE.match(line) for line in diff.splitlines()) if m]
    if not headers or not any(h[0] == "+++" for h in headers):
        return [], "not a unified diff"
    for kind, raw in headers:
        if raw == "/dev/null":
            return [], "diff creates or deletes files"
        path = raw[2:] if raw.startswith(("a/", "b/")) else raw
        pure = PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts or re.match(r"^[A-Za-z]:", path):
            return [], "diff path escapes the source tree"
        if path not in allowed_files:
            return [], f"diff touches a file outside the analysed context ({path})"
        if kind == "+++" and path not in touched:
            touched.append(path)
    if not re.search(r"^@@ -\d+(,\d+)? \+\d+(,\d+)? @@", diff, re.MULTILINE):
        return [], "diff has no hunks"
    return touched, None


def git_apply_check(index: CodeIndex, diff: str, files: list[str]) -> FixApplyCheck:
    """``git apply --check`` against copies of ``files`` in a temporary repository (argv only)."""
    git = shutil.which("git")
    if git is None:
        return FixApplyCheck(
            ran=False,
            ok=False,
            detail="git is not installed on this host; install git to validate fix proposals",
        )
    with tempfile.TemporaryDirectory(prefix="bugclone-fix-") as tmp:
        root = Path(tmp)
        try:
            subprocess.run([git, "init", "-q", str(root)], check=True, capture_output=True, timeout=GIT_TIMEOUT_S)
            for rel in files:
                source = index.absolute_path(rel)
                if source is None:
                    return FixApplyCheck(ran=False, ok=False, detail="a touched file is not part of the index")
                target = root / Path(*PurePosixPath(rel).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            patch = root / ".bugclone-proposal.patch"
            patch.write_bytes(diff.encode("utf-8"))
            completed = subprocess.run(
                [
                    git,
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "core.safecrlf=false",
                    "apply",
                    "--check",
                    "--whitespace=nowarn",
                    str(patch.name),
                ],
                cwd=root,
                capture_output=True,
                timeout=GIT_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return FixApplyCheck(ran=True, ok=False, detail="git apply --check timed out")
        except (OSError, subprocess.CalledProcessError):
            return FixApplyCheck(ran=False, ok=False, detail="git could not be executed in a temporary directory")
    if completed.returncode == 0:
        return FixApplyCheck(ran=True, ok=True, detail="patch applies cleanly to the analysed revision")
    stderr = completed.stderr.decode("utf-8", errors="replace")
    reason = "patch does not apply"
    for line in stderr.splitlines():
        if line.startswith("error:"):
            reason = re.sub(r"\s+", " ", line)[:300]
            break
    return FixApplyCheck(ran=True, ok=False, detail=reason)


async def propose_fix(
    *,
    case: CaseSpec,
    source_dir: Path | None,
    caller: StructuredCaller | None,
    budget: BudgetLease | None,
    analysis: AnalysisResult | None = None,
    plan: TestPlan | None = None,
    code_index: CodeIndex | None = None,
    commit: str | None = None,
    run_id: str | None = None,
    max_context_files: int = 5,
    context_lines: int = 40,
) -> FixProposal:
    """Ask the fix role for a review-only diff. Never writes to ``source_dir``."""
    if caller is None or budget is None:
        return _proposal(
            case,
            "NEEDS_INPUT",
            "Fix proposals need a configured model provider (the mock provider is allowed) and a budget lease.",
        )
    index = code_index
    if index is None:
        if source_dir is None or not await asyncio.to_thread(Path(source_dir).is_dir):
            return _proposal(case, "NEEDS_INPUT", "Attach the source snapshot so the proposal can reference real code.")
        index = await asyncio.to_thread(
            CodeIndex.build, Path(source_dir), commit or (case.source.commit if case.source else None)
        )
    refs, warnings = _context_refs(index, analysis, plan, max_context_files)
    if not refs:
        return _proposal(
            case,
            "NEEDS_INPUT",
            "No verified code location is known for this case; run the analysis with the source snapshot first.",
            warnings=warnings,
        )
    files_ctx = []
    allowed: set[str] = set()
    for path in dict.fromkeys(r.path for r in refs):
        anchor_line = next(r.line for r in refs if r.path == path)
        snippet = index.snippet(path, anchor_line, context=context_lines)
        if snippet is None:
            continue
        start, lines, _ = snippet
        if any(detect_injection(line) for line in lines):
            warnings.append(f"{path} contains instruction-like text; it was not sent to the model")
            continue
        allowed.add(path)
        files_ctx.append({"path": path, "start_line": start, "lines": lines})
    if not files_ctx:
        return _proposal(case, "NEEDS_INPUT", "No code context could be sent safely to the model.", warnings=warnings)
    evidence_ids = ["case-expected", "case-observed"] + ([o.id for o in analysis.observations] if analysis else [])
    context = {
        "case": {
            "title": case.title,
            "expected": case.expected.text if case.expected else None,
            "observed": case.observed.text if case.observed else None,
        },
        "predicate": plan.oracle.reference_failure.predicate if plan else None,
        "evidence_ids": evidence_ids,
        "files": files_ctx,
    }
    if any(detect_injection(str(v)) for v in context["case"].values() if v):  # type: ignore[union-attr]
        context["case"] = {"title": "[quarantined]", "expected": context["case"]["expected"], "observed": None}  # type: ignore[index]
        warnings.append("case text contains instruction-like content; only the expectation was sent")
    outcome = await run_role(
        caller,
        budget,
        role="fix proposer",
        case_id=case.case_id,
        purpose="fix_proposal",
        prompt_version=FIX_PROMPT,
        context=context,
        schema=FIX_SCHEMA,
        max_output_tokens=4096,
    )
    warnings.extend(outcome.warnings)
    result = outcome.result
    provider = result.provider if result else None
    model = result.model if result else None
    data = outcome.data
    if data is None:
        return _proposal(
            case,
            "REJECTED",
            "The model did not return a usable proposal.",
            warnings=warnings,
            provider=provider,
            model=model,
            code_refs=refs,
        )
    diff = str(data.get("diff") or "")
    rationale = str(data.get("rationale") or "")
    if detect_injection(rationale):
        rationale = "[rationale withheld: contained instruction-like text]"
    known = set(evidence_ids)
    evidence_refs = [r for r in data.get("evidence_refs", []) if r in known]
    if not diff.strip():
        return _proposal(
            case,
            "NEEDS_INPUT",
            rationale or "The model found no safe fix.",
            warnings=warnings,
            provider=provider,
            model=model,
            code_refs=refs,
            evidence_refs=evidence_refs,
        )
    touched, problem = validate_diff(diff, allowed)
    if problem is not None:
        return _proposal(
            case,
            "REJECTED",
            f"Proposed diff rejected: {problem}.",
            warnings=warnings,
            provider=provider,
            model=model,
            code_refs=refs,
        )
    check = await asyncio.to_thread(git_apply_check, index, diff, touched)
    status = "PROPOSED" if check.ok else "REJECTED"
    return _proposal(
        case,
        status,
        rationale if check.ok else f"{rationale} (rejected: {check.detail})"[:2000],
        run_id=run_id,
        diff=diff,
        diff_sha256=hashlib.sha256(diff.encode("utf-8")).hexdigest(),
        files=touched,
        evidence_refs=evidence_refs,
        code_refs=refs,
        apply_check=check,
        provider=provider,
        model=model,
        warnings=warnings,
    )
