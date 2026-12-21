# SPDX-License-Identifier: Apache-2.0
"""Review-only fix proposals (FP-17): generated through the guarded caller, stored, never applied."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FIX_MARKER, REPO_ROOT
from sqlalchemy import select

from bugclone_analysis.roles import FIX_PROMPT
from bugclone_api.db.models import Analysis, Approval, Artifact, Case, FixProposal, Run
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import ApprovalStatus, ApprovalType, ProviderLocality, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.dataset import Fixture
from bugclone_domain.models.llm import ModelCapabilities
from bugclone_llm import MockProvider
from bugclone_orchestrator.fix_proposals import (
    FixProposalGenerator,
    find_canaries,
    fixture_sensitive_values,
    proposed_file_contents,
    provider_environment,
)

PATCH = (REPO_ROOT / "examples" / "demo-order-system" / "patches" / "fix-overshipment.patch").read_text(
    encoding="utf-8"
)
DIFF = PATCH[PATCH.index("--- a/app/orders.py") :]
CANARY = "bcx_canary_" + "0123456789abcdef" * 2


class CountingProvider(MockProvider):
    """Mock provider that counts the requests that actually reached it."""

    def __init__(self, *rules: Any, locality: ProviderLocality = ProviderLocality.MOCK) -> None:
        super().__init__(rules=list(rules))
        self.requests: list[Any] = []
        self.locality = locality

    async def capabilities(self) -> ModelCapabilities:
        caps = await super().capabilities()
        if self.locality == ProviderLocality.MOCK:
            return caps
        return caps.model_copy(
            update={"provider": "openai", "locality": self.locality, "destination": "api.example.invalid"}
        )

    async def generate(self, request: Any, schema: dict[str, Any], budget: Any) -> Any:
        self.requests.append(request)
        return await super().generate(request, schema, budget)


def patch_rule(request: Any, schema: dict[str, Any]) -> dict[str, Any] | None:
    """Scripted fix role: proposes the demo's known-good patch when app/orders.py is in the context."""
    if request.prompt_version != FIX_PROMPT:
        return None
    if "app/orders.py" not in "".join(m.content for m in request.messages):
        return {"diff": "", "rationale": "orders module not in context", "evidence_refs": [], "confidence": "UNCERTAIN"}
    return {
        "diff": DIFF,
        "rationale": "The guard ignores quantities already shipped; compare with the remaining quantity.",
        "evidence_refs": ["case-expected", "case-observed"],
        "confidence": "LIKELY",
    }


async def _reproduced(stack: Any, sha: str | None = None) -> tuple[str, str]:
    project = await stack.project()
    source = await stack.source(project, sha or stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return case, run_id


async def _anchor(stack: Any, case_id: str) -> None:
    """A finished analysis whose verified code reference anchors the over-shipment guard."""
    async with stack.ctx.database.transaction() as session:
        session.add(
            Analysis(
                id=new_id(),
                case_id=case_id,
                status=analysis_service.DONE,
                verdict_hint="PLAN_READY",
                missing_inputs=[],
                code_refs=[
                    {"path": "app/orders.py", "line": 107, "excerpt": 'if quantity > order["ordered_quantity"]:'}
                ],
                warnings=[],
            )
        )


async def _request(stack: Any, case_id: str, run_id: str, key: str) -> str:
    out = await stack.post(
        f"/cases/{case_id}/fix-proposals", {"run_id": run_id, "max_context_files": 3, "idempotency_key": key}
    )
    assert out["status"] == "PENDING"
    return str(out["id"])


async def _generate(stack: Any, proposal_id: str, provider: Any) -> dict[str, Any]:
    await FixProposalGenerator(stack.ctx, provider_factory=lambda _settings: provider).generate(
        {"fix_proposal_id": proposal_id}
    )
    return dict(await stack.get(f"/fix-proposals/{proposal_id}"))


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


@pytest.mark.req("FP-17", "FR-20")
async def test_a_checked_diff_is_stored_with_file_contents_and_never_applied(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _reproduced(stack)
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        await _anchor(stack, case)
        repo_before = _tree_digest(stack.repo.path)
        proposal_id = await _request(stack, case, run_id, "fix-1")
        provider = CountingProvider(patch_rule)
        out = await _generate(stack, proposal_id, provider)
        assert out["status"] == "PROPOSED", out["rationale"]
        assert len(provider.requests) == 1
        assert out["requires_approval_for_pr"] is True
        assert out["diff_artifact_id"] and out["files_artifact_id"]
        assert f"run:{run_id}" in out["evidence_refs"]
        assert any(ref.startswith("code:app/orders.py:") for ref in out["evidence_refs"])
        assert f"diff-sha256:{hashlib.sha256(DIFF.encode()).hexdigest()}" in out["evidence_refs"]
        async with stack.ctx.database.session() as session:
            diff_row = await session.get(Artifact, out["diff_artifact_id"])
            files_row = await session.get(Artifact, out["files_artifact_id"])
            assert diff_row is not None and files_row is not None
            diff_bytes = await stack.ctx.artifacts.read_bytes(to_ref(diff_row))
            files = json.loads(await stack.ctx.artifacts.read_bytes(to_ref(files_row)))
        assert diff_bytes.decode("utf-8") == DIFF
        assert [f["path"] for f in files] == ["app/orders.py"]
        assert FIX_MARKER in files[0]["content"] and "QUANTITY_EXCEEDS_ORDER" not in files[0]["content"]
        # Never applied: the repository is untouched and a fresh run on the same source still fails.
        assert _tree_digest(stack.repo.path) == repo_before
        rerun = await stack.start_run(case, plan_id="overshipment-plan")
        await stack.drain()
        assert (await stack.run(rerun))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        # A redelivered message leaves the finished proposal unchanged and calls no model.
        await FixProposalGenerator(stack.ctx, provider_factory=lambda _s: provider).generate(
            {"fix_proposal_id": proposal_id}
        )
        assert len(provider.requests) == 1


@pytest.mark.req("FP-17", "T-10", "FR-05")
async def test_a_canary_in_the_context_never_reaches_the_provider(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _reproduced(stack)
        await _anchor(stack, case)
        async with stack.ctx.database.transaction() as session:
            row = await session.get(Case, case)
            assert row is not None
            # Simulates seeded test material that slipped past ingestion redaction.
            row.observed = {"kind": "text", "text": f"shipped 18 of 15, token {CANARY}"}
        proposal_id = await _request(stack, case, run_id, "fix-canary")
        provider = CountingProvider(patch_rule)
        out = await _generate(stack, proposal_id, provider)
        assert provider.requests == [], "the egress scanner blocks the request before the provider"
        assert out["status"] == "FAILED"
        assert out["diff_artifact_id"] is None
        assert CANARY not in json.dumps(out)


@pytest.mark.req("FP-17", "FR-05")
async def test_an_external_provider_waits_for_a_human_send_approval(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _reproduced(stack)
        await _anchor(stack, case)
        proposal_id = await _request(stack, case, run_id, "fix-ext")
        provider = CountingProvider(patch_rule, locality=ProviderLocality.REMOTE)
        out = await _generate(stack, proposal_id, provider)
        assert out["status"] == "NEEDS_INPUT"
        assert provider.requests == []
        approval_ref = next(ref for ref in out["evidence_refs"] if ref.startswith("approval:"))
        async with stack.ctx.database.session() as session:
            approval = await session.get(Approval, approval_ref.split(":", 1)[1])
            assert approval is not None
            assert approval.approval_type == ApprovalType.SEND_SANITIZED_TO_PROVIDER
            assert approval.status == ApprovalStatus.PENDING


@pytest.mark.req("FP-17")
async def test_a_run_without_a_reproduced_failure_needs_input(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _reproduced(stack)
        async with stack.ctx.database.transaction() as session:
            row = await session.get(Run, run_id)
            assert row is not None and row.status == RunStatus.COMPLETED
            row.verdict = Verdict.FLAKY  # a completed run whose failure was not reproduced consistently
        proposal_id = await _request(stack, case, run_id, "fix-none")
        provider = CountingProvider(patch_rule)
        out = await _generate(stack, proposal_id, provider)
        assert out["status"] == "NEEDS_INPUT" and "FLAKY" in out["rationale"]
        assert provider.requests == []


@pytest.mark.req("FP-17")
async def test_the_queued_message_uses_the_settings_provider_and_stays_review_only(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case, run_id = await _reproduced(stack)
        proposal_id = await _request(stack, case, run_id, "fix-default")
        await stack.drain()
        out = await stack.get(f"/fix-proposals/{proposal_id}")
        # The default mock rules know no fix for this guard: an honest NEEDS_INPUT, nothing stored.
        assert out["status"] == "NEEDS_INPUT", out["rationale"]
        assert out["diff_artifact_id"] is None and out["files_artifact_id"] is None
        async with stack.ctx.database.session() as session:
            row = (await session.execute(select(FixProposal).where(FixProposal.id == proposal_id))).scalar_one()
            assert row.finished_at is not None


@pytest.mark.req("FP-17")
def test_proposed_contents_come_from_a_throw_away_copy(tmp_path: Path) -> None:
    source = tmp_path / "src"
    (source / "app").mkdir(parents=True)
    original = "a = 1\nb = 2\n"
    (source / "app" / "m.py").write_bytes(original.encode())
    diff = "--- a/app/m.py\n+++ b/app/m.py\n@@ -1,2 +1,2 @@\n a = 1\n-b = 2\n+b = 3\n"
    contents, problem = proposed_file_contents(source, diff, ["app/m.py"])
    assert problem == "" and contents == {"app/m.py": "a = 1\nb = 3\n"}
    assert (source / "app" / "m.py").read_bytes().decode() == original
    assert proposed_file_contents(source, diff, ["../outside.py"])[0] is None
    assert (
        proposed_file_contents(source, "--- a/app/m.py\n+++ b/app/m.py\n@@ -1 +1 @@\n-zzz\n+y\n", ["app/m.py"])[0]
        is None
    )


@pytest.mark.req("FP-17", "FR-33")
def test_privacy_inputs_are_derived_from_case_material_and_sensitive_columns() -> None:
    assert find_canaries([f"x {CANARY} y", "none", CANARY]) == [CANARY]
    fixture = Fixture.model_validate(
        {
            "tables": {
                "public.customers": [{"id": 1, "email": "ann@example.invalid", "tier": "gold"}],
                "orders": [{"id": 7, "note": "abc"}],
            }
        }
    )
    assert fixture_sensitive_values(fixture, ["customers.email", "orders.note"]) == ["ann@example.invalid"]
    assert fixture_sensitive_values(fixture, []) == []


@pytest.mark.req("FP-17")
def test_the_provider_configuration_comes_from_the_settings() -> None:
    class Settings:
        llm_provider = "ollama"
        llm_model = "local-model"
        llm_base_url = "http://127.0.0.1:11434"
        llm_api_key_ref = None

    env = provider_environment(Settings(), {"BUGCLONE_LLM_PROVIDER": "openai", "BUGCLONE_LLM_FIXTURES_DIR": "f"})
    assert env["BUGCLONE_LLM_PROVIDER"] == "ollama" and env["BUGCLONE_LLM_MODEL"] == "local-model"
    assert env["BUGCLONE_LLM_BASE_URL"] == "http://127.0.0.1:11434" and env["BUGCLONE_LLM_FIXTURES_DIR"] == "f"
    assert "BUGCLONE_LLM_API_KEY_REF" not in env
