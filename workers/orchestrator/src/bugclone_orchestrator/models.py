# SPDX-License-Identifier: Apache-2.0
"""Public result models of capsule replay and fix verification (INTERFACES §3)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from bugclone_domain.enums import ExitCode, FixVerdict, RunStatus, Verdict
from bugclone_domain.models.oracle import OracleResult, VerificationSummary

ReplayStatus = Literal["COMPLETED", "FAILED", "POLICY_DENIED", "CANCELLED"]


PrerequisiteKind = Literal[
    "adapter",
    "support_profile",
    "host",
    "source",
    "lockfile",
    "dependency_graph",
    "image",
    "fixture_set",
    "event",
    "device",
]


class PrerequisiteCheck(BaseModel):
    """One prerequisite of a capsule on the replaying host (FP-28, FT-24); names and digests only."""

    model_config = ConfigDict(extra="forbid")

    kind: PrerequisiteKind
    name: str
    required: str
    found: str | None = None
    ok: bool
    remediation: str | None = None


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReplayStatus = Field(
        description="RunStatus value: COMPLETED when the oracle ran, FAILED for infrastructure/config/blocked"
    )
    blocked: bool = Field(default=False, description="A host backend or approval was missing (see remediation)")
    capsule_id: str | None = None
    manifest_hash: str | None = None
    capsule_verdict: Verdict | None = None
    signature_verified: bool | None = None
    source: str | None = Field(default=None, description="How the application source was obtained")
    source_verified: bool = False
    reasons: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    error_code: str | None = None
    message: str | None = None
    remediation: str | None = None
    duration_ms: int = 0
    exit_code: int = int(ExitCode.INFRA_OR_CONFIG)

    @property
    def run_status(self) -> RunStatus:
        return RunStatus(self.status)


class ReplayResult(_Result):
    """Local replay of a capsule: N fresh replays + negative control, aggregated by the oracle."""

    verdict: Verdict = Verdict.NOT_EVALUATED
    repetitions: int = 0
    verification: VerificationSummary | None = None
    results: list[OracleResult] = Field(default_factory=list)
    negative_control: OracleResult | None = None
    matches_capsule: bool | None = Field(default=None, description="Replay verdict equals the capsule's verdict")
    prerequisites: list[PrerequisiteCheck] = Field(
        default_factory=list, description="Checks of the capsule's portability document on this host"
    )


class FixVerificationResult(_Result):
    """Fix verification: the bugged baseline still fails, the patched source passes N times and the
    negative control passes on the patch (Master §7.7, §11, T-18)."""

    verdict: FixVerdict = FixVerdict.NOT_TESTED
    baseline_still_fails: bool | None = None
    baseline: list[OracleResult] = Field(default_factory=list)
    on_patch: list[OracleResult] = Field(default_factory=list)
    patch_control: OracleResult | None = None
    repetitions: int = 0
