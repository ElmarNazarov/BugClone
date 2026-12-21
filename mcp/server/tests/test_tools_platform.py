# SPDX-License-Identifier: Apache-2.0
"""§19.4 MCP tools against the real API: visual comparison, experiments and fix comparison (FR-41)."""

from __future__ import annotations

import io

import pytest

from bugclone_api.db.models import Source
from bugclone_api.services import experiments as experiment_service
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import FixVerdict, RunStatus, SourceKind, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import VerificationSummary
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult

from .conftest import ApiEnv, structured, tool_error


def _png(block: tuple[int, int, int, int] | None = None) -> bytes:
    image_module = pytest.importorskip("PIL.Image", reason="the visual comparison needs Pillow")
    image = image_module.new("RGB", (40, 30), (200, 30, 30))
    if block is not None:
        image.paste((20, 20, 220), block)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.req("FR-16", "FR-41")
async def test_visual_comparison_tool_masks_and_threshold(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    expected = await api.upload(
        project["id"], _png(), name="expected.png", media="image/png", role="reference_screenshot"
    )
    actual = await api.upload(
        project["id"], _png((30, 20, 38, 28)), name="actual.png", media="image/png", role="screenshot"
    )
    async with api.mcp() as mcp:
        for artifact, role in ((expected, "reference_screenshot"), (actual, "screenshot")):
            structured(
                await mcp.call_tool(
                    "bugclone_attach_artifact", {"case_id": case["id"], "artifact_id": artifact["id"], "role": role}
                )
            )
        different = structured(await mcp.call_tool("bugclone_get_visual_comparison", {"case_id": case["id"]}))
        assert different["conclusion"] == "DIFFERENT"
        assert (different["expected_artifact_id"], different["actual_artifact_id"]) == (expected["id"], actual["id"])
        assert different["viewport"] == [40, 30] and different["regions"]
        diff = different["diff_artifact"]
        assert diff["id"] == different["diff_artifact_id"] and diff["media_type"] == "image/png"
        # derived from restricted screenshots: listed as metadata only, never previewed over MCP
        assert diff["policy"]["restricted"] is True and diff["preview_resource"] is None
        masked = structured(
            await mcp.call_tool(
                "bugclone_get_visual_comparison",
                {
                    "case_id": case["id"],
                    "expected_artifact_id": expected["id"],
                    "actual_artifact_id": actual["id"],
                    "masks": [{"x0": 0.5, "y0": 0.5, "x1": 1.0, "y1": 1.0}],
                    "threshold": 10,
                },
            )
        )
        assert masked["conclusion"] == "SAME" and masked["masks_applied"] == 1
        inverted = tool_error(
            await mcp.call_tool(
                "bugclone_get_visual_comparison",
                {"case_id": case["id"], "masks": [{"x0": 0.9, "y0": 0.0, "x1": 0.1, "y1": 1.0}]},
            )
        )
        assert inverted["code"] == "VALIDATION_FAILED"
        outside = tool_error(
            await mcp.call_tool(
                "bugclone_get_visual_comparison",
                {"case_id": case["id"], "masks": [{"x0": 0, "y0": 0, "x1": 2, "y1": 1}]},
            )
        )
        assert outside["code"] == "VALIDATION_FAILED"
        missing = tool_error(await mcp.call_tool("bugclone_get_visual_comparison", {"case_id": "case-missing"}))
        assert missing["code"] == "NOT_FOUND"


@pytest.mark.req("FP-13", "FR-33", "FR-41")
async def test_experiment_tools_queue_read_and_cancel(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    args = {
        "case_id": case["id"],
        "kind": "flaky_repeat",
        "attempts": 3,
        "seeds": [1, 2, 3],
        "idempotency_key": "exp-key-0001",
    }
    async with api.mcp() as mcp:
        started = structured(await mcp.call_tool("bugclone_run_experiment", args))
        assert started["outcome"] == "started"
        experiment_id = started["experiment"]["experiment_id"]
        assert started["experiment"]["status"] == "QUEUED" and started["experiment"]["terminal"] is False
        again = structured(await mcp.call_tool("bugclone_run_experiment", args))
        assert again["experiment"]["experiment_id"] == experiment_id

        async with api.tx() as session:
            await experiment_service.mark_running(session, experiment_id)
            await experiment_service.record_attempt(
                session, experiment_id, AttemptSummary(attempt=1, seed=1, outcome="MATCHED_FAILURE", duration_ms=40)
            )
        partial = structured(await mcp.call_tool("bugclone_get_experiment", {"experiment_id": experiment_id}))
        assert partial["experiment"]["status"] == "SEARCHING"
        assert partial["experiment"]["result"]["strict_verdict"] == "PENDING"
        assert [a["outcome"] for a in partial["experiment"]["result"]["attempts"]] == ["MATCHED_FAILURE"]

        async with api.tx() as session:
            for attempt, outcome in ((2, "MATCHED_FAILURE"), (3, "PASSED")):
                await experiment_service.record_attempt(
                    session, experiment_id, AttemptSummary(attempt=attempt, seed=attempt, outcome=outcome)
                )
            await experiment_service.finish(
                session,
                experiment_id,
                ExperimentResult(
                    experiment_id=experiment_id,
                    case_id=case["id"],
                    kind="flaky_repeat",
                    profile_fingerprint="sha256:" + "a" * 16,
                    strict_verdict="FLAKY",
                    match_count=2,
                    confidence_interval=(0.2, 0.94),
                ),
            )
        done = structured(await mcp.call_tool("bugclone_get_experiment", {"experiment_id": experiment_id}))
        result = done["experiment"]["result"]
        assert done["experiment"]["status"] == "COMPLETED" and done["experiment"]["terminal"] is True
        assert (result["strict_verdict"], result["match_count"], result["sample_count"]) == ("FLAKY", 2, 3)
        assert result["confidence_interval"] == [0.2, 0.94]
        assert "statistics" in result["statistics_note"]
        assert "experiment.result.attempts[].outcome" in done["untrusted_fields"]
        finished = tool_error(await mcp.call_tool("bugclone_cancel_experiment", {"experiment_id": experiment_id}))
        assert finished["code"] in {"CONFLICT", "INVALID_STATE_TRANSITION"}, finished

        second = structured(await mcp.call_tool("bugclone_run_experiment", {**args, "idempotency_key": "exp-key-0002"}))
        cancelled = structured(
            await mcp.call_tool("bugclone_cancel_experiment", {"experiment_id": second["experiment"]["experiment_id"]})
        )
        assert cancelled["outcome"] == "cancel_requested"
        assert cancelled["experiment"]["status"] in {"CANCELLING", "CANCELLED"}

        bad_kind = tool_error(
            await mcp.call_tool("bugclone_run_experiment", {**args, "kind": "chaos_monkey", "idempotency_key": "k-3x"})
        )
        assert bad_kind["code"] == "VALIDATION_FAILED"
        stray_profile = tool_error(
            await mcp.call_tool(
                "bugclone_run_experiment",
                {**args, "fault_profile": {"latency_ms": 200}, "idempotency_key": "exp-key-0004"},
            )
        )
        assert stray_profile["code"] == "VALIDATION_FAILED"  # the API refuses a fault profile outside fault_injection
        missing = tool_error(await mcp.call_tool("bugclone_get_experiment", {"experiment_id": "exp-missing"}))
        assert missing["code"] == "NOT_FOUND"


async def _patched_source(api: ApiEnv, project_id: str) -> str:
    async with api.tx() as session:
        source = Source(
            id=new_id(),
            project_id=project_id,
            kind=SourceKind.GIT_REVISION,
            repo_uri_redacted="https://git.example.test/shop.git",
            commit_sha="e" * 40,
            created_by=api.owner.id,
        )
        session.add(source)
        await session.flush()
        return str(source.id)


@pytest.mark.req("FR-34", "FR-41", "T-22")
async def test_compare_fix_reports_the_oracle_fix_verdict(api: ApiEnv) -> None:
    project = await api.create_project()
    case = await api.create_case(project["id"])
    baseline = await api.create_run(case["id"])
    await api.complete_run(baseline["id"])
    source_id = await _patched_source(api, project["id"])
    async with api.mcp() as mcp:
        requested = structured(
            await mcp.call_tool("bugclone_request_capsule", {"run_id": baseline["id"], "idempotency_key": "cap-fix-01"})
        )
        capsule_id = requested["capsule"]["capsule_id"]
        await api.build_capsule(capsule_id, project_id=project["id"], run_id=baseline["id"], case_id=case["id"])
        job = structured(
            await mcp.call_tool(
                "bugclone_verify_fix",
                {"capsule_id": capsule_id, "approved_source_id": source_id, "idempotency_key": "fix-key-0002"},
            )
        )
        assert job["outcome"] == "started" and job["run"]["kind"] == "verify_fix"
        run_id = job["run"]["run_id"]

        pending = structured(await mcp.call_tool("bugclone_compare_fix", {"run_id": run_id}))
        assert pending["outcome"] == "pending" and pending["decided_by"] == "deterministic_oracle"
        assert pending["capsule_id"] == capsule_id
        assert pending["baseline"]["run_id"] == baseline["id"] and pending["baseline"]["verdict"] == "NO_REPRODUCTION"
        assert pending["patched"]["verification"] is None

        verification = VerificationSummary(
            matched_replays=0,
            total_replays=3,
            negative_control="PASS",
            verdict=Verdict.NO_REPRODUCTION,
            reasons=["the reference failure no longer occurs on the patched revision"],
        )
        async with api.tx() as session:
            await run_service.transition(session, run_id, RunStatus.INGESTING)
            await run_service.transition(session, run_id, RunStatus.PLANNING)
            await run_service.set_outcome(
                session,
                run_id,
                verdict=Verdict.NO_REPRODUCTION,
                verification=verification,
                fix_verdict=FixVerdict.VERIFIED_ON_PATCH,
            )
            await run_service.transition(session, run_id, RunStatus.COMPLETED)
        decided = structured(await mcp.call_tool("bugclone_compare_fix", {"run_id": run_id}))
        assert decided["outcome"] == "verified_on_patch" and decided["fix_verdict"] == "VERIFIED_ON_PATCH"
        assert decided["patched"]["terminal"] is True
        assert decided["patched"]["verification"]["total_replays"] == 3
        assert decided["patched"]["verification"]["reasons"] == list(verification.reasons)
        assert "no longer reproduces" in decided["meaning"]
        assert decided["baseline"]["run_id"] == baseline["id"]

        not_a_fix = tool_error(await mcp.call_tool("bugclone_compare_fix", {"run_id": baseline["id"]}))
        assert not_a_fix["code"] == "VALIDATION_FAILED" and "bugclone_verify_fix" in not_a_fix["remediation"]
        missing = tool_error(await mcp.call_tool("bugclone_compare_fix", {"run_id": "run-missing"}))
        assert missing["code"] == "NOT_FOUND"
