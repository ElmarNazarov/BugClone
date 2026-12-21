# SPDX-License-Identifier: Apache-2.0
"""Analysis with the privacy pre-egress scanner: a canary or secret that slipped into evidence never reaches
the model; the deterministic analysis stands (FR-05, T-10, TH-05). Synthetic data only."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bugclone_analysis import MOCK_RULES, analyze_case
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_llm import MockProvider, StructuredCaller, privacy_scanner

privacy = pytest.importorskip("bugclone_privacy")


def _leaky(text: str) -> Observation:
    """An observation whose sanitizer missed a value (simulated)."""
    return Observation(
        id="obs-leak",
        case_id="case-demo",
        source_artifact_id="art-log",
        locator=Locator(artifact_id="art-log", kind="line", line=3),
        fact_kind=FactKind.OBSERVED,
        text_sanitized=text,
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.log",
        data={"type": "log_record", "level": "ERROR"},
    )


def _sent(provider: MockProvider) -> str:
    return json.dumps([getattr(call, "model_dump", lambda: call)() for call in provider.calls], default=str)


@pytest.mark.req("FR-05", "T-10", "TH-05")
@pytest.mark.parametrize("kind", ["canary", "secret"])
async def test_privacy_scanner_blocks_leaked_values_in_analysis_prompts(
    kind: str, make_case: Any, data_app: Any, data_source: Any, lease: Any
) -> None:
    canary = privacy.make_canary()
    leaked = canary if kind == "canary" else "sessionid=0a1b2c3d4e5f6a7b8c9d0e1f"
    provider = MockProvider(rules=list(MOCK_RULES))
    caller = StructuredCaller(
        provider,
        policy=ProjectPolicy(),
        case_allows_external=False,
        approved_external=False,
        scanner=privacy_scanner(canaries=[canary]),
    )
    case = make_case(
        "Customer revenue report double counts orders",
        expected="customer_revenue.revenue == sum(orders.amount)",
        category="data",
    )
    _, clean_plan = await analyze_case(
        case=case, observations=[], app_spec=data_app, source_dir=data_source, caller=caller, budget=lease()
    )
    assert clean_plan is not None and provider.calls, "clean prompts are sent"
    provider.calls.clear()
    result, plan = await analyze_case(
        case=case,
        observations=[_leaky(f"revenue job failed while reading {leaked}")],
        app_spec=data_app,
        source_dir=data_source,
        caller=caller,
        budget=lease(),
    )
    assert plan is not None and plan.provenance.planner == "deterministic"
    assert any("did not contribute (denied_by_policy)" in w for w in result.warnings)
    assert leaked not in _sent(provider), "the leaked value never reaches the model"
    assert all(leaked not in w for w in result.warnings)
