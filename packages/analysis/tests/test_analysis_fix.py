# SPDX-License-Identifier: Apache-2.0
"""Review-only fix proposals (FP-17): validated diff, git apply --check on a copy, never applied."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from bugclone_analysis import analyze_case, propose_fix, validate_diff
from bugclone_analysis.roles import FIX_PROMPT

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed on this host")


def _digest(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _diff_rule(diff: str, rationale: str = "scripted"):
    def rule(request, schema):
        if request.prompt_version != FIX_PROMPT:
            return None
        return {"diff": diff, "rationale": rationale, "evidence_refs": ["case-expected"], "confidence": "LIKELY"}

    return rule


@pytest.fixture
async def order_analysis(make_case, order_app, order_source, demo_openapi):
    case = make_case(
        "Order shipped more than ordered",
        description="Shipping order 42 in two steps is accepted.",
        expected="shipped <= ordered",
        observed="Shipped 18 / Ordered 15",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    assert plan is not None
    return case, result, plan


@needs_git
@pytest.mark.req("FP-17", "FR-20")
async def test_known_overshipment_pattern_is_proposed_and_checked(order_analysis, order_source, mock_caller, lease):
    case, result, plan = order_analysis
    before = _digest(order_source)
    proposal = await propose_fix(
        case=case, source_dir=order_source, caller=mock_caller(), budget=lease(), analysis=result, plan=plan
    )
    assert proposal.status == "PROPOSED", proposal.rationale
    assert proposal.files == ["app/main.py"]
    assert "-    if qty > order.ordered:" in proposal.diff
    assert "+    if order.shipped + qty > order.ordered:" in proposal.diff
    assert proposal.apply_check is not None and proposal.apply_check.ran and proposal.apply_check.ok
    assert proposal.diff_sha256 == hashlib.sha256(proposal.diff.encode()).hexdigest()
    assert proposal.requires_approval_for_pr is True and proposal.auto_applied is False
    assert proposal.provider == "mock" and proposal.evidence_refs == ["case-expected", "case-observed"]
    assert any(r.path == "app/main.py" and r.verified for r in proposal.code_refs)
    # Never applied to the snapshot.
    assert _digest(order_source) == before


@needs_git
@pytest.mark.req("FP-17")
async def test_known_null_field_pattern_for_express(make_case, api_app, api_source, demo_openapi, mock_caller, lease):
    case = make_case(
        "Invoice total fails with HTTP 500",
        expected="GET /invoices/{id}/total returns 200",
        observed="GET /invoices/7/total returned 500 TOTAL_OVERFLOW when a line has NULL discount",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=api_app, openapi=demo_openapi["api"], source_dir=api_source
    )
    before = _digest(api_source)
    proposal = await propose_fix(
        case=case, source_dir=api_source, caller=mock_caller(), budget=lease(), analysis=result, plan=plan
    )
    assert proposal.status == "PROPOSED", proposal.rationale
    assert "+  const discount = Number.parseFloat(line.discount ?? 0);" in proposal.diff
    assert proposal.apply_check.ok
    assert _digest(api_source) == before


@needs_git
@pytest.mark.req("FP-17")
async def test_diff_that_does_not_apply_is_rejected(order_analysis, order_source, mock_caller, lease):
    case, result, plan = order_analysis
    stale = (
        "--- a/app/main.py\n+++ b/app/main.py\n@@ -16,3 +16,3 @@\n"
        "     qty = body['quantity']\n-    if qty > order.limit:\n+    if qty >= order.limit:\n"
        '         raise HTTPException(status_code=409, detail="over shipment")\n'
    )
    proposal = await propose_fix(
        case=case,
        source_dir=order_source,
        caller=mock_caller(_diff_rule(stale)),
        budget=lease(),
        analysis=result,
        plan=plan,
    )
    assert proposal.status == "REJECTED"
    assert proposal.apply_check.ran and not proposal.apply_check.ok
    assert "rejected" in proposal.rationale


@pytest.mark.req("FP-17", "TH-09")
@pytest.mark.parametrize(
    ("diff", "problem"),
    [
        ("--- a/app/other.py\n+++ b/app/other.py\n@@ -1 +1 @@\n-a\n+b\n", "outside the analysed context"),
        ("--- /dev/null\n+++ b/app/new.py\n@@ -0,0 +1 @@\n+x\n", "creates or deletes"),
        ("--- a/../x.py\n+++ b/../x.py\n@@ -1 +1 @@\n-a\n+b\n", "escapes"),
        ("diff --git a/app/main.py b/app/main.py\nnew mode 100755\n", "modes"),
        ("just some prose", "not a unified diff"),
    ],
)
async def test_unsafe_diffs_are_rejected_before_git(order_analysis, order_source, mock_caller, lease, diff, problem):
    case, result, plan = order_analysis
    proposal = await propose_fix(
        case=case,
        source_dir=order_source,
        caller=mock_caller(_diff_rule(diff)),
        budget=lease(),
        analysis=result,
        plan=plan,
    )
    assert proposal.status == "REJECTED" and problem in proposal.rationale
    assert proposal.apply_check is None and proposal.diff is None


@pytest.mark.req("FP-17")
def test_validate_diff_size_limit():
    big = "--- a/f.py\n+++ b/f.py\n@@ -1 +1 @@\n" + "+x\n" * 10_000
    assert validate_diff(big, {"f.py"}) == ([], "diff exceeds the size limit")


@pytest.mark.req("FP-17")
async def test_empty_model_diff_needs_input(order_analysis, order_source, mock_caller, lease):
    case, result, plan = order_analysis
    proposal = await propose_fix(
        case=case,
        source_dir=order_source,
        caller=mock_caller(_diff_rule("", "no safe fix")),
        budget=lease(),
        analysis=result,
        plan=plan,
    )
    assert proposal.status == "NEEDS_INPUT" and proposal.rationale == "no safe fix"


@pytest.mark.req("FP-17")
async def test_without_caller_or_code_location_needs_input(make_case, tmp_path, mock_caller, lease):
    case = make_case("x", expected="shipped <= ordered")
    no_caller = await propose_fix(case=case, source_dir=tmp_path, caller=None, budget=None)
    assert no_caller.status == "NEEDS_INPUT" and "model provider" in no_caller.rationale
    (tmp_path / "unrelated.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    no_refs = await propose_fix(case=case, source_dir=tmp_path, caller=mock_caller(), budget=lease())
    assert no_refs.status == "NEEDS_INPUT" and "verified code location" in no_refs.rationale
    missing = await propose_fix(case=case, source_dir=tmp_path / "missing", caller=mock_caller(), budget=lease())
    assert missing.status == "NEEDS_INPUT"


@pytest.mark.req("FP-17")
async def test_missing_git_is_reported_honestly(order_analysis, order_source, mock_caller, lease, monkeypatch):
    import bugclone_analysis.fix as fix_module

    monkeypatch.setattr(fix_module.shutil, "which", lambda name: None)
    case, result, plan = order_analysis
    proposal = await propose_fix(
        case=case, source_dir=order_source, caller=mock_caller(), budget=lease(), analysis=result, plan=plan
    )
    assert proposal.status == "REJECTED"
    assert not proposal.apply_check.ran and "git is not installed" in proposal.apply_check.detail


@pytest.mark.req("FP-17", "FR-05")
async def test_model_failure_is_rejected_not_faked(order_analysis, order_source, mock_caller, lease):
    case, result, plan = order_analysis
    proposal = await propose_fix(
        case=case, source_dir=order_source, caller=mock_caller(), budget=lease(calls=0), analysis=result, plan=plan
    )
    assert proposal.status == "REJECTED" and proposal.diff is None
    assert any("quota" in w for w in proposal.warnings)
