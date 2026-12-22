# SPDX-License-Identifier: Apache-2.0
"""All control-plane tables (Master §6.1 + §19.4 + §21.6)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from bugclone_api.db.ddl import audit_trigger_statements
from bugclone_api.db.models.cases import (
    Analysis,
    Artifact,
    Case,
    CaseArtifact,
    Hypothesis,
    Observation,
    Source,
    TestPlanRecord,
    VisualTimelineRecord,
)
from bugclone_api.db.models.discovery import (
    CampaignApproval,
    CampaignSchedule,
    CoverageSnapshot,
    DiscoveryAction,
    DiscoveryCampaign,
    DiscoveryEpisode,
    DiscoveryFinding,
    DiscoveryState,
    DiscoveryTransition,
    FindingOccurrence,
    InvariantSpecRecord,
)
from bugclone_api.db.models.governance import (
    Approval,
    AuditChainHead,
    AuditEvent,
    AuditExport,
    Capsule,
    OutboxMessage,
)
from bugclone_api.db.models.identity import IdempotencyRecord, Membership, Principal, Project, ServiceToken
from bugclone_api.db.models.platform import (
    AdapterInstallation,
    CapabilityProfile,
    DeviceProfileRecord,
    Experiment,
    ExperimentAttempt,
    FixProposal,
    IntegrationPublication,
    ProjectIntegration,
    RateLimitBucket,
    WebhookReceipt,
    Worker,
    WorkerLease,
    WorkerPool,
)
from bugclone_api.db.models.runs import (
    Activity,
    ActivityReceipt,
    Candidate,
    DatasetReportRecord,
    DatasetSpecRecord,
    DependencyPlanRecord,
    OracleRun,
    Run,
    RunEvent,
    RunSpec,
    Sandbox,
    StorePlanRecord,
    UsageCounter,
)


def _create_audit_triggers(target: sa.Table, connection: sa.Connection, **_: Any) -> None:
    for statement in audit_trigger_statements(connection.dialect.name):
        connection.exec_driver_sql(statement)


sa.event.listen(AuditEvent.__table__, "after_create", _create_audit_triggers)

__all__ = [
    "Activity",
    "ActivityReceipt",
    "AdapterInstallation",
    "Analysis",
    "Approval",
    "Artifact",
    "AuditChainHead",
    "AuditEvent",
    "AuditExport",
    "CampaignApproval",
    "CampaignSchedule",
    "Candidate",
    "CapabilityProfile",
    "Capsule",
    "Case",
    "CaseArtifact",
    "CoverageSnapshot",
    "DatasetReportRecord",
    "DatasetSpecRecord",
    "DependencyPlanRecord",
    "DeviceProfileRecord",
    "DiscoveryAction",
    "DiscoveryCampaign",
    "DiscoveryEpisode",
    "DiscoveryFinding",
    "DiscoveryState",
    "DiscoveryTransition",
    "Experiment",
    "ExperimentAttempt",
    "FindingOccurrence",
    "FixProposal",
    "Hypothesis",
    "IdempotencyRecord",
    "IntegrationPublication",
    "InvariantSpecRecord",
    "Membership",
    "Observation",
    "OracleRun",
    "OutboxMessage",
    "Principal",
    "Project",
    "ProjectIntegration",
    "RateLimitBucket",
    "Run",
    "RunEvent",
    "RunSpec",
    "Sandbox",
    "ServiceToken",
    "Source",
    "StorePlanRecord",
    "TestPlanRecord",
    "UsageCounter",
    "VisualTimelineRecord",
    "WebhookReceipt",
    "Worker",
    "WorkerLease",
    "WorkerPool",
]
