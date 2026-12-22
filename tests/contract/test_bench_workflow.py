# SPDX-License-Identifier: Apache-2.0
"""Contract of the full benchmark workflow (FP-29, BD-22): both locked suites, every case, sharded
over GitHub-hosted runners within the 6 h job limit, merged into one bench-report.v1 report with an
anonymised raw-metrics export."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bugclone_bench import shards

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "benchmark-full.yml"
HOSTED_JOB_LIMIT_MIN = 360
#: Room for checkout, dependency sync and building the images before the first case starts.
SETUP_MARGIN_MIN = 60

LoadYaml = Callable[[Path], Any]


@pytest.fixture(scope="module")
def workflow(load_yaml: LoadYaml) -> dict[str, Any]:
    assert WORKFLOW.is_file(), "the full benchmark workflow exists"
    data: dict[str, Any] = load_yaml(WORKFLOW)
    return data


def _steps_text(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) + str(step.get("uses", "")) for step in job.get("steps", []))


def _input_default(workflow: dict[str, Any], name: str) -> str:
    triggers = workflow.get(True, workflow.get("on"))
    return str(triggers["workflow_dispatch"]["inputs"][name]["default"])


@pytest.mark.req("FP-29", "FT-25", "NFR-26")
def test_runs_on_dispatch_and_weekly_schedule(workflow: dict[str, Any]) -> None:
    triggers = workflow.get(True, workflow.get("on"))
    assert set(triggers) == {"workflow_dispatch", "schedule"}, "never on pull requests: one round is 6-10 h"
    crons = [entry["cron"] for entry in triggers["schedule"]]
    assert len(crons) == 1
    _minute, _hour, day_of_month, month, day_of_week = crons[0].split()
    assert day_of_month == "*" and month == "*" and re.fullmatch(r"[0-6]", day_of_week), "weekly"
    inputs = triggers["workflow_dispatch"]["inputs"]
    for name in ("repro_shards", "discovery_shards", "case_timeout", "campaign_timeout", "require_pass"):
        assert name in inputs, name
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] is False


@pytest.mark.req("FP-29", "FT-25")
def test_plan_shard_merge_jobs(workflow: dict[str, Any]) -> None:
    jobs = workflow["jobs"]
    assert set(jobs) == {"plan", "shard", "merge"}
    plan, shard, merge = jobs["plan"], jobs["shard"], jobs["merge"]
    assert "bugclone_bench.shards matrix" in _steps_text(plan)
    assert "matrix" in plan["outputs"]
    assert shard["needs"] == "plan"
    assert shard["strategy"]["fail-fast"] is False
    assert "fromJSON(needs.plan.outputs.matrix)" in str(shard["strategy"]["matrix"])
    text = _steps_text(shard)
    assert "scripts/dev/build_images.py" in text, "every shard builds the images it runs"
    assert "bugclone_bench.shards run" in text
    for flag in ("--in-process", "--approve", "--no-baseline", "--case-timeout", "--campaign-timeout"):
        assert flag in text, flag
    for reserved in ("--case ", "--split", "--limit", "--app "):
        assert reserved not in text, f"the shard selection is set by the shard runner, not {reserved}"
    upload = [s for s in shard["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert upload and upload[0].get("if") == "always()", "raw shard results are uploaded even on failure"
    assert "matrix.name" in str(upload[0]["with"]["name"])
    assert set(merge["needs"]) == {"plan", "shard"}
    assert "!cancelled()" in str(merge["if"]), "the merge also runs when a shard failed"
    merge_text = _steps_text(merge)
    assert "actions/download-artifact@" in merge_text
    assert "bugclone_bench.shards merge" in merge_text
    assert "bugclone_bench.raw_metrics" in merge_text
    assert "GITHUB_STEP_SUMMARY" in merge_text


@pytest.mark.req("FP-29", "FT-25")
def test_default_shards_fit_the_hosted_job_limit(workflow: dict[str, Any]) -> None:
    jobs = workflow["jobs"]
    for name, job in jobs.items():
        assert 0 < int(job["timeout-minutes"]) <= HOSTED_JOB_LIMIT_MIN, name
    shard_timeout = int(jobs["shard"]["timeout-minutes"])
    budget = {
        "bugclone-bench": (
            int(_input_default(workflow, "repro_shards")),
            float(_input_default(workflow, "case_timeout")),
        ),
        "discovery-bench": (
            int(_input_default(workflow, "discovery_shards")),
            float(_input_default(workflow, "campaign_timeout")),
        ),
    }
    for suite, (count, timeout_s) in budget.items():
        items = len(shards.suite_item_ids(suite))
        worst = math.ceil(items / count) * timeout_s / 60
        assert worst + SETUP_MARGIN_MIN <= shard_timeout, f"{suite}: {worst:.0f} min worst case per shard"
    matrix = shards.build_matrix({suite: count for suite, (count, _) in budget.items()})
    covered = sum(entry["items"] for entry in matrix["include"])
    assert covered == 86 + 47, "the default matrix covers every case and scenario"


@pytest.mark.req("FP-29", "TH-10")
def test_inputs_reach_scripts_only_through_env(workflow: dict[str, Any]) -> None:
    for job_name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            assert "${{" not in str(step.get("run", "")), f"{job_name}: expressions go through env"
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


@pytest.mark.req("FP-29")
def test_the_in_process_worker_of_every_shard_gets_the_dataset_engine(workflow: dict[str, Any]) -> None:
    """Without ``BUGCLONE_ENGINE_IMAGE`` (or a native binary) the in-process worker has no dataset engine:
    reduction is skipped and no dataset negative control can be generated, so data-caused failures are
    never verified. The image is the one ``scripts/dev/build_images.py`` builds (default tag ``dev``)."""
    steps = workflow["jobs"]["shard"]["steps"]
    build = next(s for s in steps if "build_images.py" in str(s.get("run", "")))
    assert "--only" not in str(build["run"]), "the optional engine image is built with the others"
    run = next(s for s in steps if "bugclone_bench.shards run" in str(s.get("run", "")))
    assert run["env"]["BUGCLONE_ENGINE_IMAGE"] == "bugclone/engine:dev"


@pytest.mark.req("FP-29")
def test_every_shard_keeps_the_worker_log_of_its_runs(workflow: dict[str, Any]) -> None:
    """Regression (run 50903972980): nine cases ended ERROR "run ended FAILED" and the reason was only in
    the in-process worker's log, which lived in a temporary home that was deleted. The shard runs in
    the job's BugClone home and uploads its logs directory (never the home: it holds the token file)."""
    steps = workflow["jobs"]["shard"]["steps"]
    run = next(s for s in steps if "bugclone_bench.shards run" in str(s.get("run", "")))
    assert '--home "$BUGCLONE_HOME"' in run["run"]
    upload = next(s for s in steps if s.get("name") == "Upload worker logs")
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "${{ runner.temp }}/bugclone-home/logs/"
