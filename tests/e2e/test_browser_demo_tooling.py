# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the two browser demos of Master §19.8 in ``scripts/demo/run_demo.py`` (no Docker, no API).

``demo-screenshot`` files the order-system case with a synthetic screenshot as its only evidence and must
run a plan that spans UI, API and database; ``demo-webkit-only`` reproduces a WebKit defect and requires
the cross-browser lab to verify WebKit and to find no reproduction on Chromium and Firefox. The stack
runs are in ``.github/workflows/demo-browser.yml``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ArtifactStatus, RunStatus
from bugclone_domain.models.oracle import TestPlan, UiAction
from bugclone_domain.models.platform import ExperimentResult, ExperimentVariantResult


def _demo(demo_mod: ModuleType, client: Any, case: str) -> tuple[Any, list[str]]:
    lines: list[str] = []
    opts = demo_mod.DemoOptions(interactive=False, case=case)
    return demo_mod.Demo(client, opts, demo_mod.DemoSummary(api_url="http://127.0.0.1:1"), lines.append), lines


def _result(verdicts: dict[str, str], *, engine_specific: bool, negative: str = "PASS") -> ExperimentResult:
    variants = [
        ExperimentVariantResult(
            name=name,
            kind="browser",
            ref=name,
            match_count=3 if v == "VERIFIED_REPRODUCTION" else 0,
            sample_count=3,
            strict_verdict=v,
            negative_control=negative,
        )
        for name, v in verdicts.items()
    ]
    return ExperimentResult(
        experiment_id="exp-1",
        case_id="case-1",
        kind="cross_browser",
        profile_fingerprint="sha256:" + "0" * 64,
        strict_verdict=verdicts.get("webkit", "NOT_EVALUATED"),
        parameters={"arm_verdicts": verdicts, "engine_specific": engine_specific},
        variants=variants,
    )


@pytest.mark.req("FR-48", "FP-09")
def test_the_screenshot_demo_files_a_png_and_requires_a_ui_api_db_analysis_plan(
    scripts: tuple[ModuleType, ModuleType], tmp_path: Path
) -> None:
    _, demo_mod = scripts
    case = demo_mod.CASES["demo-screenshot"]
    assert case.app_name == "demo-order-system" and case.directory.name == "demo-order-system"
    assert case.evidence_role == "screenshot" and not case.observed and case.default_plan == "analysis"
    assert case.plan_profile == ("ui", "api", "db") and not case.cross_browser
    assert "Shipped 18 / Ordered 15" in case.screenshot_lines
    png = demo_mod.render_screenshot(case.screenshot_lines, tmp_path / "shot.png")
    with Image.open(png) as image:
        assert image.format == "PNG" and image.width == 1200 and image.height > 72 * len(case.screenshot_lines)
        # dark text was drawn: the page is not blank
        assert image.convert("L").getextrema()[0] < 64


class UploadClient:
    """The SDK calls ``Demo.create_case`` makes."""

    def __init__(self) -> None:
        self.cases: list[dict[str, Any]] = []
        self.uploads: list[tuple[Path, str, str]] = []
        self.attached: list[tuple[str, str, str]] = []

    async def create_case(
        self, project_id: str, title: str, expected: Any, observed: Any, source_id: str, **kw: Any
    ) -> Any:
        self.cases.append({"title": title, "expected": expected, "observed": observed, **kw})
        return SimpleNamespace(id="case-1")

    async def upload_artifact(self, project_id: str, path: Path, *, role: str, media_type: str) -> Any:
        self.uploads.append((path, role, media_type))
        assert path.name
        return SimpleNamespace(id="art-1", status=ArtifactStatus.VALIDATED)

    async def attach_artifact(self, case_id: str, artifact_id: str, role: str) -> None:
        self.attached.append((case_id, artifact_id, role))


@pytest.mark.req("FR-48", "FP-09")
def test_the_screenshot_case_carries_no_observed_text_only_the_screenshot(
    scripts: tuple[ModuleType, ModuleType], tmp_path: Path
) -> None:
    _, demo_mod = scripts
    client = UploadClient()
    demo, _ = _demo(demo_mod, client, "demo-screenshot")
    assert asyncio.run(demo.create_case("prj-1", "src-1", tmp_path)) == "case-1"
    (created,) = client.cases
    assert created["observed"] is None and created["expected"] == "shipped <= ordered"
    ((path, role, media_type),) = client.uploads
    assert (role, media_type, path.suffix) == ("screenshot", "image/png", ".png") and path.is_file()
    assert client.attached == [("case-1", "art-1", "screenshot")]
    assert demo.s.evidence_role == "screenshot" and demo.s.evidence_artifact_id == "art-1"


@pytest.mark.req("FR-48", "FP-07", "FP-09")
def test_a_plan_that_does_not_span_ui_api_and_db_fails_the_demo(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    demo, _ = _demo(demo_mod, UploadClient(), "demo-webkit-only")
    full = demo_mod.approved_oracle_plan(demo_mod.CASES["demo-webkit-only"], "case-1")
    assert demo_mod.plan_profile(full) == ["ui", "api", "db"]
    demo.require_profile(full)
    assert demo.s.plan_profile == ["ui", "api", "db"]
    api_only = demo_mod.approved_oracle_plan(demo_mod.CASES["demo-api"], "case-1")
    with pytest.raises(demo_mod.DemoError) as caught:
        demo.require_profile(api_only)
    assert caught.value.step == "plan" and "UI" in caught.value.reason and "DB" in caught.value.reason


@pytest.mark.req("FR-48", "FP-07")
def test_the_webkit_oracle_runs_every_browser_step_in_webkit(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    case = demo_mod.CASES["demo-webkit-only"]
    assert case.cross_browser == ("chromium", "firefox", "webkit") and case.affected_browser == "webkit"
    plan: TestPlan = demo_mod.approved_oracle_plan(case, "case-1")
    ui = [a for a in [*plan.oracle.actions, *plan.oracle.observe] if isinstance(a, UiAction)]
    assert len(ui) == 2 and {a.browser for a in ui} == {"webkit"}
    assert [s.action for s in ui[0].steps] == ["goto", "fill", "click", "expect_visible"]
    assert plan.fixture_strategy.root_tables == ["public.orders"]
    assert [p["id"] for p in plan.fixture_strategy.predicates] == ["overshipment-trigger"]
    compile_executable_plan(plan.oracle)
    # the declared category is the kind the oracle derives from the failed checks, so a run can match it
    from bugclone_oracle.signature import signature_kind

    kinds = {c.id: c.kind for c in plan.oracle.expected}
    failed = [kinds[i] for i in plan.oracle.reference_failure.failed_check_ids]
    category = plan.oracle.reference_failure.category
    assert signature_kind(category, failed) == category


@pytest.mark.req("FR-48", "FP-07")
@pytest.mark.parametrize(
    ("verdicts", "engine_specific", "negative", "problem"),
    [
        (
            {"chromium": "NO_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "VERIFIED_REPRODUCTION"},
            True,
            "PASS",
            None,
        ),
        (
            {"chromium": "VERIFIED_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "VERIFIED_REPRODUCTION"},
            True,
            "PASS",
            "chromium",
        ),
        (
            {"chromium": "NO_REPRODUCTION", "firefox": "NOT_EVALUATED", "webkit": "VERIFIED_REPRODUCTION"},
            True,
            "PASS",
            "firefox",
        ),
        (
            {"chromium": "NO_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "NO_REPRODUCTION"},
            False,
            "PASS",
            "webkit",
        ),
        (
            {"chromium": "NO_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "VERIFIED_REPRODUCTION"},
            False,
            "PASS",
            "engine-specific",
        ),
        (
            {"chromium": "NO_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "VERIFIED_REPRODUCTION"},
            True,
            "FAIL",
            "negative control",
        ),
    ],
    ids=["webkit-only", "chromium-too", "firefox-blocked", "nowhere", "not-engine-specific", "negative-fails"],
)
def test_the_cross_browser_lab_must_verify_webkit_and_reproduce_nowhere_else(
    scripts: tuple[ModuleType, ModuleType],
    verdicts: dict[str, str],
    engine_specific: bool,
    negative: str,
    problem: str | None,
) -> None:
    _, demo_mod = scripts
    problems = demo_mod.judge_cross_browser(
        _result(verdicts, engine_specific=engine_specific, negative=negative),
        "webkit",
        ["chromium", "firefox", "webkit"],
    )
    if problem is None:
        assert problems == []
    else:
        assert problems and any(problem in p for p in problems), problems


def _summary(**update: Any) -> dict[str, Any]:
    base = {
        "case": "demo-webkit-only",
        "run_status": "COMPLETED",
        "verdict": "VERIFIED_REPRODUCTION",
        "matched_replays": 3,
        "total_replays": 3,
        "negative_control": "PASS",
        "capsule_signature_verified": True,
        "offline_replay_verdict": "VERIFIED_REPRODUCTION",
        "offline_replay_matches_capsule": True,
        "offline_negative_control": "PASS",
        "fix_verdict": "VERIFIED_ON_PATCH",
        "evidence_role": "log",
        "plan_source": "approved-oracle",
        "plan_profile": ["ui", "api", "db"],
        "arm_verdicts": {
            "chromium": "NO_REPRODUCTION",
            "firefox": "NO_REPRODUCTION",
            "webkit": "VERIFIED_REPRODUCTION",
        },
        "engine_specific": True,
    }
    return {**base, **update}


@pytest.mark.req("FR-48", "FP-07", "FP-09")
def test_the_ci_gate_accepts_only_the_complete_demo_results(
    scripts: tuple[ModuleType, ModuleType], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import importlib

    importlib.import_module("run_demo")
    check = importlib.import_module("check_demo_summary")
    try:
        assert check.problems(_summary()) == []
        screenshot = _summary(
            case="demo-screenshot",
            evidence_role="screenshot",
            plan_source="analysis",
            arm_verdicts={},
            engine_specific=None,
        )
        assert check.problems(screenshot) == []
        assert any("plan_source" in p for p in check.problems({**screenshot, "plan_source": "approved-oracle"}))
        assert any("evidence_role" in p for p in check.problems({**screenshot, "evidence_role": "log"}))
        assert any("missing ['db']" in p for p in check.problems(_summary(plan_profile=["ui", "api"])))
        assert any("firefox" in p for p in check.problems(_summary(arm_verdicts={"chromium": "NO_REPRODUCTION"})))
        assert any("fix_verdict" in p for p in check.problems(_summary(fix_verdict="NOT_VERIFIED")))
        assert any("replays" in p for p in check.problems(_summary(matched_replays=2)))
        path = tmp_path / "summary.json"
        path.write_text(json.dumps(_summary(engine_specific=False)), encoding="utf-8")
        assert check.main([str(path)]) == 1
        assert "engine_specific" in capsys.readouterr().out
        path.write_text(json.dumps(_summary()), encoding="utf-8")
        assert check.main([str(path)]) == 0
        assert check.main([str(tmp_path / "missing.json")]) == 2
    finally:
        sys.modules.pop("check_demo_summary", None)


@pytest.mark.req("FR-48", "FP-07")
def test_a_run_that_did_not_verify_names_the_checks_that_passed_or_failed(
    scripts: tuple[ModuleType, ModuleType],
) -> None:
    from bugclone_domain.enums import OracleOutcome
    from bugclone_domain.models.oracle import AssertionResult, OracleResult

    _, demo_mod = scripts
    passed = OracleResult(
        run_id="run-1",
        run_index=1,
        outcome=OracleOutcome.PASS,
        assertions=[AssertionResult(id="api-shipped-within-ordered", phase="expected", passed=True, actual=14)],
    )
    failed = OracleResult(
        run_id="run-1",
        run_index=2,
        outcome=OracleOutcome.DIFFERENT_FAILURE,
        is_negative_control=True,
        assertions=[AssertionResult(id="ui-summary", phase="expected", passed=False, actual="Shipped 16 / Ordered 15")],
        notes=["UI step actions[0].steps[2] (click) failed; the scenario did not reach the target state"],
    )
    lines = demo_mod.oracle_result_lines([passed, failed])
    assert lines[0] == "oracle attempt 1: PASS; all 1 checks passed"
    assert lines[1].startswith("oracle negative control 2: DIFFERENT_FAILURE; expected ui-summary failed")
    assert "Shipped 16 / Ordered 15" in lines[1]
    assert lines[1].endswith(
        "; note: UI step actions[0].steps[2] (click) failed; the scenario did not reach the target state"
    )


class ExperimentClient:
    def __init__(self, result: ExperimentResult, status: RunStatus = RunStatus.COMPLETED) -> None:
        self.result, self.status = result, status
        self.created: list[dict[str, Any]] = []

    async def create_experiment(self, case_id: str, **kw: Any) -> Any:
        self.created.append({"case_id": case_id, **kw})
        return SimpleNamespace(id="exp-1", status=RunStatus.QUEUED, result=None)

    async def wait_for_experiment(self, experiment_id: str, *, timeout: float) -> Any:  # noqa: ASYNC109 (SDK signature)
        return SimpleNamespace(id=experiment_id, status=self.status, result=self.result)


@pytest.mark.req("FR-48", "FP-07")
def test_the_demo_runs_the_cross_browser_lab_and_records_the_arms(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    good = {"chromium": "NO_REPRODUCTION", "firefox": "NO_REPRODUCTION", "webkit": "VERIFIED_REPRODUCTION"}
    client = ExperimentClient(_result(good, engine_specific=True))
    demo, _ = _demo(demo_mod, client, "demo-webkit-only")
    asyncio.run(demo.cross_browser("case-1"))
    (created,) = client.created
    assert created["kind"] == "cross_browser" and created["browsers"] == ["chromium", "firefox", "webkit"]
    assert created["attempts"] == demo_mod.CROSS_BROWSER_ATTEMPTS == 9
    assert demo.s.arm_verdicts == good and demo.s.engine_specific is True and demo.s.experiment_status == "COMPLETED"

    bad = ExperimentClient(_result({**good, "chromium": "VERIFIED_REPRODUCTION"}, engine_specific=True))
    demo, _ = _demo(demo_mod, bad, "demo-webkit-only")
    with pytest.raises(demo_mod.DemoError) as caught:
        asyncio.run(demo.cross_browser("case-1"))
    assert caught.value.step == "cross-browser" and "chromium" in caught.value.reason

    failed = ExperimentClient(_result(good, engine_specific=True), status=RunStatus.FAILED)
    demo, _ = _demo(demo_mod, failed, "demo-webkit-only")
    with pytest.raises(demo_mod.DemoError, match="experiment status FAILED"):
        asyncio.run(demo.cross_browser("case-1"))
