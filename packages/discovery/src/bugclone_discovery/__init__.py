# SPDX-License-Identifier: Apache-2.0
"""BugClone Autonomous Bug Discovery (spec §21).

Bounded, seeded, policy-checked exploration of a sandboxed application: an application model built
from the approved OpenAPI contract, app manifest and reference dataset; stateful exploration
strategies; built-in and approved invariants; deduplicated findings with severity and triage;
coverage reporting; and the finding-to-reproduction handoff (OracleSpec derived from the violated
rule). Every action runs through ``bugclone_runner`` against synthetic data only.
"""

from __future__ import annotations

from bugclone_discovery.appmodel import AppModel, LoadedApp, Operation, build_app_model, load_app
from bugclone_discovery.bench import BenchReport, BenchScore, GroundTruth, run_bench, run_campaign, score_findings
from bugclone_discovery.engine import CampaignResult, DiscoveryEngine, EngineConfig
from bugclone_discovery.findings import EngineFinding, FindingBook
from bugclone_discovery.handoff import build_test_plan, derive_oracle
from bugclone_discovery.invariants import InvariantSet, Violation
from bugclone_discovery.recorder import MemoryRecorder, Progress, Recorder
from bugclone_discovery.sandbox import DockerSandbox, Sandbox
from bugclone_discovery.schedules import CronSchedule, next_run

__version__ = "1.0.0"

__all__ = [
    "AppModel",
    "BenchReport",
    "BenchScore",
    "CampaignResult",
    "CronSchedule",
    "DiscoveryEngine",
    "DockerSandbox",
    "EngineConfig",
    "EngineFinding",
    "FindingBook",
    "GroundTruth",
    "InvariantSet",
    "LoadedApp",
    "MemoryRecorder",
    "Operation",
    "Progress",
    "Recorder",
    "Sandbox",
    "Violation",
    "__version__",
    "build_app_model",
    "build_test_plan",
    "derive_oracle",
    "load_app",
    "next_run",
    "run_bench",
    "run_campaign",
    "score_findings",
]
