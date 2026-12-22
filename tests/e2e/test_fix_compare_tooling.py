# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the patch comparison demo (``scripts/demo/fix_compare.py``; Master §19.8, FP-17, FT-12).

No Docker and no API: the candidate manifest, the reproducible candidate commits, the comparison of a
product report with the recorded expectation and the Markdown table are checked as data. The run
itself (``.github/workflows/demo-fix-compare.yml``) drives the real stack.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "demo" / "fix_compare.py"


@pytest.fixture(scope="module")
def fc() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bugclone_demo_fix_compare", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bugclone_demo_fix_compare"] = module
    spec.loader.exec_module(module)
    return module


def _report(verdict: str, reasons: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "kind": "VERIFY_FIX",
        "status": "COMPLETED",
        "fix_verdict": verdict,
        "summary": f"Fix verdict {verdict}: " + "; ".join(reasons),
        "verification": {"reasons": reasons, "outcomes": ["PASS", "PASS", "PASS"], "negative_control": "PASS"},
        "limitations": [],
        **extra,
    }


@pytest.mark.req("FP-17", "FT-12")
def test_the_order_demo_compares_a_reference_fix_with_three_wrong_candidates(fc: ModuleType) -> None:
    candidates = fc.load_candidates("demo-order-system")
    verdicts = {c.id: c.expected_fix_verdict for c in candidates}
    assert verdicts == {
        "remaining-check": "VERIFIED_ON_PATCH",
        "symptom-only": "REGRESSION_FOUND",
        "breaks-accepted-shipments": "REGRESSION_FOUND",
        "irrelevant": "REGRESSION_FOUND",
    }
    reference = [c for c in candidates if c.source == fc.REFERENCE]
    assert [c.id for c in reference] == ["remaining-check"] and reference[0].patch is None
    assert all(c.expected_reasons for c in candidates)


@pytest.mark.req("FP-17", "FT-12")
def test_every_candidate_patch_applies_to_the_bugged_demo_and_touches_only_the_app(
    fc: ModuleType, tmp_path: Path
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is required")
    shutil.copytree(REPO_ROOT / "examples" / "demo-order-system" / "app", tmp_path / "app")
    for cand in fc.load_candidates("demo-order-system"):
        if cand.patch is None:
            continue
        text = Path(cand.patch).read_text(encoding="utf-8")
        touched = {line[6:] for line in text.splitlines() if line.startswith("+++ b/")}
        assert touched == {"app/orders.py"}, cand.id
        check = subprocess.run(
            ["git", "apply", "--check", cand.patch], cwd=tmp_path, capture_output=True, text=True, check=False
        )
        assert check.returncode == 0, (cand.id, check.stderr)


@pytest.mark.req("FP-17", "FT-12")
def test_candidate_commits_are_reproducible_and_leave_the_demo_repository_untouched(
    fc: ModuleType, tmp_path: Path
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is required")
    out = subprocess.run(
        [
            sys.executable,
            str(fc.HERE / "setup_demo_repos.py"),
            "--home",
            str(tmp_path / "home"),
            "--demo",
            "demo-order-system",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(out.stdout)["demo-order-system"]
    repo = Path(info["path"])
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    candidates = fc.load_candidates("demo-order-system")
    first = fc.build_candidate_commits(repo, info["bugged_sha"], info["fixed_sha"], candidates, tmp_path / "a")
    second = fc.build_candidate_commits(repo, info["bugged_sha"], info["fixed_sha"], candidates, tmp_path / "b")
    assert first == second
    assert first["remaining-check"] == info["fixed_sha"]
    patched = [first[c.id] for c in candidates if c.patch is not None]
    assert len(set(patched)) == len(patched) and info["bugged_sha"] not in patched
    clone = tmp_path / "a" / "candidates-repo"
    for commit in patched:
        parent = subprocess.run(
            ["git", "-C", str(clone), "rev-parse", f"{commit}~1"], capture_output=True, text=True, check=True
        )
        assert parent.stdout.strip() == info["bugged_sha"]
        names = subprocess.run(
            ["git", "-C", str(clone), "diff", "--name-only", f"{commit}~1", commit],
            capture_output=True,
            text=True,
            check=True,
        )
        assert names.stdout.split() == ["app/orders.py"]
    after = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=True
    )
    assert after.stdout == head.stdout and status.stdout == ""


@pytest.mark.req("FP-17", "FT-12", "FR-26")
def test_the_product_verdict_is_compared_with_the_expectation_never_replaced(fc: ModuleType) -> None:
    cand = next(c for c in fc.load_candidates("demo-order-system") if c.id == "breaks-accepted-shipments")
    ok = fc.judge(cand, _report("REGRESSION_FOUND", ["negative control fails on the patch (DIFFERENT_FAILURE)"]))
    assert ok.as_expected and ok.problems == [] and ok.fix_verdict == "REGRESSION_FOUND"

    other = fc.judge(cand, _report("VERIFIED_ON_PATCH", ["3 run(s) pass on the patch"]))
    assert not other.as_expected
    assert other.fix_verdict == "VERIFIED_ON_PATCH"  # what the product said, unchanged
    assert "fix verdict VERIFIED_ON_PATCH, expected REGRESSION_FOUND" in other.problems
    assert "no reason contains 'negative control fails on the patch'" in other.problems

    unfinished = fc.judge(cand, _report("NOT_TESTED", [], status="FAILED", summary="Run finished with status FAILED"))
    assert not unfinished.as_expected
    assert "run status FAILED, expected COMPLETED" in unfinished.problems
    assert "the report summary does not state the fix verdict" in unfinished.problems

    wrong_kind = fc.judge(cand, _report("REGRESSION_FOUND", ["negative control fails on the patch"], kind="REPLAY"))
    assert "run kind REPLAY, expected VERIFY_FIX" in wrong_kind.problems


@pytest.mark.req("FP-17", "FT-12")
def test_the_comparison_table_lists_every_candidate_with_its_reasons(fc: ModuleType) -> None:
    candidates = fc.load_candidates("demo-order-system")
    results = []
    for cand in candidates:
        result = fc.judge(cand, _report(cand.expected_fix_verdict, [f"{cand.expected_reasons[0]} (x)"]))
        result.commit = "c" * 40
        results.append(result)
    results[1] = fc.judge(candidates[1], _report("INCONCLUSIVE", ["the baseline was not re-checked"]))
    results[1].commit = "d" * 40
    doc = fc.comparison_document({"case": "demo-order-system", "capsule_id": "cap-1"}, results)
    assert doc["all_as_expected"] is False and len(doc["candidates"]) == 4
    md = fc.render_markdown(doc)
    for cand in candidates:
        assert f"| {cand.id}: " in md
    assert "**INCONCLUSIVE**" in md and "MISMATCH: fix verdict INCONCLUSIVE, expected REGRESSION_FOUND" in md
    assert "All candidates as expected: **no**" in md
    assert fc.comparison_document({}, [])["all_as_expected"] is False


@pytest.mark.req("FP-17")
@pytest.mark.parametrize(
    ("candidate", "message"),
    [
        (
            {
                "id": "x",
                "title": "t",
                "source": "patch",
                "patch": "missing.patch",
                "expected_fix_verdict": "NOT_TESTED",
            },
            "patch 'missing.patch' is missing",
        ),
        (
            {"id": "x", "title": "t", "source": "reference", "patch": None, "expected_fix_verdict": "FIXED"},
            "unknown expected_fix_verdict 'FIXED'",
        ),
        (
            {"id": "x", "title": "t", "source": "reference", "patch": "a.patch", "expected_fix_verdict": "NOT_TESTED"},
            "takes no patch",
        ),
    ],
)
def test_an_invalid_candidate_manifest_blocks(
    fc: ModuleType, tmp_path: Path, candidate: dict[str, Any], message: str
) -> None:
    folder = tmp_path / "demo-x"
    folder.mkdir()
    (folder / "a.patch").write_text("", encoding="utf-8")
    other = {"id": "y", "title": "t", "source": "reference", "patch": None, "expected_fix_verdict": "NOT_TESTED"}
    manifest = {"schema_version": fc.SCHEMA_VERSION, "case": "demo-x", "candidates": [candidate, other]}
    (folder / "candidates.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(fc.DemoError) as caught:
        fc.load_candidates("demo-x", root=tmp_path)
    assert message in caught.value.reason and caught.value.exit_code == fc.EXIT_BLOCKED
