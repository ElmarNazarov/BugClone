# SPDX-License-Identifier: Apache-2.0
"""Analysis when an input is missing or a model misbehaves (T-15, T-27, FR-18, FR-19).

* T-15 (analysis side): without the source the analysis keeps to the observed UI symptom: no code
  reference, one symptom hypothesis citing the screenshot, the source asked for. The verdict
  itself (SYMPTOM_REPRODUCED) is the oracle's, tested in packages/oracle.
* T-27: an unavailable provider or unparseable model output never breaks the analysis: every role
  call is bounded, the failure is a structured warning, no other provider is tried and the
  deterministic result stands.
"""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_analysis import analyze_case
from bugclone_domain.enums import ConfidenceClass, FactKind, ModelErrorClass
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation
from bugclone_llm import MockProvider
from bugclone_llm.errors import ModelError


def _screenshot(case_id: str) -> Observation:
    return Observation(
        id="obs-shot-1",
        case_id=case_id,
        source_artifact_id="art-shot",
        locator=Locator(artifact_id="art-shot", kind="bbox", page=1),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="Shipped 18 / Ordered 15",
        confidence_class=ConfidenceClass.LIKELY,
        extractor="ocr",
    )


@pytest.mark.req("FR-18", "T-15")
async def test_without_source_the_analysis_keeps_to_the_ui_symptom(make_case):
    case = make_case(
        "Order page shows more shipped than ordered", expected="shipped <= ordered", observed="Shipped 18 / Ordered 15"
    ).model_copy(update={"source": None})
    result, plan = await analyze_case(case=case, observations=[_screenshot(case.case_id)])
    assert plan is None
    assert result.verdict_hint == "HYPOTHESIS_ONLY"
    assert result.code_refs == []
    (hypothesis,) = result.hypotheses
    assert "obs-shot-1" in hypothesis.evidence_refs
    assert "Shipped 18 / Ordered 15" in hypothesis.statement
    source = next(m for m in result.missing_inputs if m.field == "source")
    assert source.blocking


class _FailingProvider(MockProvider):
    """A local mock provider whose every call fails with ``error`` or returns schema-invalid output."""

    def __init__(self, error: ModelErrorClass | None) -> None:
        super().__init__(rules=[self._rule])
        self.error = error
        self.requests: list[Any] = []

    def _rule(self, request: Any, schema: dict[str, Any]) -> dict[str, Any] | None:
        self.requests.append(request)
        if self.error is not None:
            raise ModelError(self.error, f"scripted {self.error.value}")
        return {"unexpected": "not the requested structure"}


@pytest.mark.req("FR-19", "T-27")
@pytest.mark.parametrize(
    "error",
    [ModelErrorClass.UNAVAILABLE, ModelErrorClass.TIMEOUT, None],
    ids=lambda e: getattr(e, "value", "unparseable"),
)
async def test_a_failing_model_leaves_the_deterministic_plan_with_a_structured_warning(
    make_case, order_app, demo_openapi, mock_caller, lease, error
):
    case = make_case("Order 42 shipped more than ordered", expected="shipped <= ordered")
    baseline, baseline_plan = await analyze_case(
        case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"]
    )
    provider = _FailingProvider(error)
    caller = mock_caller(provider=provider)
    result, plan = await analyze_case(
        case=case,
        observations=[],
        app_spec=order_app,
        openapi=demo_openapi["order"],
        caller=caller,
        budget=lease(),
    )
    assert baseline_plan is not None and plan is not None
    assert plan.provenance.planner == "deterministic"
    assert [c.model_dump() for c in plan.oracle.expected] == [c.model_dump() for c in baseline_plan.oracle.expected]
    assert result.verdict_hint == baseline.verdict_hint
    failed = [w for w in result.warnings if "did not contribute" in w]
    assert failed, result.warnings
    assert all("the deterministic analysis stands" in w for w in failed)
    roles = len(failed)
    per_call = 1 if error is not None else 1 + caller.max_repairs
    assert 0 < len(provider.requests) <= roles * per_call, "model calls are bounded, never retried without limit"
    assert (await caller.capabilities()).provider == "mock", "no other provider is tried"
