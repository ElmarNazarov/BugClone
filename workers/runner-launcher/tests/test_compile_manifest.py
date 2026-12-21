# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_domain.enums import ApprovalType, RunProfile
from bugclone_domain.models.common import ResourceLimits
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.constants import (
    LABEL_EXPIRES_AT,
    LABEL_MANIFEST_ID,
    LABEL_OCI_RUNTIME,
    LABEL_PROFILE,
    LABEL_PROJECT_ID,
    LABEL_RUN_ID,
)
from bugclone_runner.policy import PolicyRule, compile_launch_manifest, validate_launch_manifest

ALL_PROFILES = [RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED, RunProfile.CLUSTER]
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _compile(app: Any, *, policy: ProjectPolicy | None = None, granted: set[ApprovalType] | None = None) -> Any:
    return compile_launch_manifest(
        app,
        project_id="prj-1",
        run_id="run-1",
        policy=policy or ProjectPolicy(allowed_profiles=ALL_PROFILES),
        granted=granted or set(),
        now=NOW,
    )


def _rules(decision: Any) -> set[str]:
    return {v.rule for v in decision.violations}


@pytest.mark.req("FR-11", "NFR-06")
def test_manifest_has_limits_labels_and_expiry(h: Any) -> None:
    app = h.app_spec(runtime={"cpu_cores": 16, "memory_mib": 65536, "pids": 4096, "ttl_seconds": 86400})
    policy = ProjectPolicy(
        allowed_profiles=ALL_PROFILES,
        limits=ResourceLimits(cpu_cores=4, memory_mib=8192, disk_mib=20480, pids=512, ttl_seconds=3600),
    )
    manifest, decision = _compile(app, policy=policy)
    assert decision.allowed, decision.violations
    rt = manifest.runtime
    assert (rt.cpu_cores, rt.memory_mib, rt.pids, rt.ttl_seconds) == (4, 8192, 512, 3600)
    assert rt.network == "isolated"
    assert manifest.labels[LABEL_RUN_ID] == "run-1"
    assert manifest.labels[LABEL_PROJECT_ID] == "prj-1"
    assert manifest.labels[LABEL_PROFILE] == "local_trusted"
    assert manifest.labels[LABEL_MANIFEST_ID] == manifest.manifest_id
    assert int(manifest.labels[LABEL_EXPIRES_AT]) == int(NOW.timestamp()) + 3600
    assert manifest.snapshot_sha256 == app.source.snapshot_sha256
    assert manifest.app_spec_hash.startswith("sha256:")
    assert manifest.build_egress_allowed is False
    assert validate_launch_manifest(manifest).allowed


@pytest.mark.req("FR-17")
def test_manifest_id_is_deterministic(h: Any) -> None:
    app = h.app_spec()
    first, _ = _compile(app)
    second, _ = _compile(app)
    assert first.manifest_id == second.manifest_id
    third, _ = _compile(app, granted={ApprovalType.ENABLE_DEPENDENCY_EGRESS})
    assert third.manifest_id != first.manifest_id


@pytest.mark.req("FR-13", "TH-02")
def test_build_egress_requires_approval(h: Any) -> None:
    app = h.app_spec()
    denied, _ = _compile(app)
    allowed, decision = _compile(app, granted={ApprovalType.ENABLE_DEPENDENCY_EGRESS})
    assert decision.allowed
    assert denied.build_egress_allowed is False
    assert allowed.build_egress_allowed is True


@pytest.mark.req("FR-13")
def test_build_egress_irrelevant_without_builds(h: Any) -> None:
    app = h.app_spec(
        services=[{"name": "db", "role": "target_database", "image": "postgres:16.16-alpine"}],
        api_service=None,
    )
    manifest, _ = _compile(app, granted={ApprovalType.ENABLE_DEPENDENCY_EGRESS})
    assert manifest.build_egress_allowed is False


@pytest.mark.req("FR-11", "TH-03")
def test_hardened_profile_pins_runsc(h: Any) -> None:
    manifest, decision = _compile(h.app_spec(runtime={"profile": "hardened"}))
    assert decision.allowed
    assert manifest.labels[LABEL_OCI_RUNTIME] == "runsc"


@pytest.mark.req("FR-11")
def test_profile_not_allowed(h: Any) -> None:
    _, decision = _compile(h.app_spec(runtime={"profile": "cluster"}), policy=ProjectPolicy())
    assert PolicyRule.PROFILE_NOT_ALLOWED.value in _rules(decision)


@pytest.mark.req("FR-11", "TH-03")
def test_require_hardened(h: Any) -> None:
    policy = ProjectPolicy(require_hardened=True, default_profile=RunProfile.HARDENED)
    _, decision = _compile(h.app_spec(), policy=policy, granted={ApprovalType.CHANGE_ISOLATION_PROFILE})
    assert PolicyRule.HARDENED_REQUIRED.value in _rules(decision)


@pytest.mark.req("FR-11")
def test_isolation_downgrade_needs_approval(h: Any) -> None:
    policy = ProjectPolicy(default_profile=RunProfile.HARDENED)
    _, denied = _compile(h.app_spec(), policy=policy)
    assert PolicyRule.ISOLATION_DOWNGRADE.value in _rules(denied)
    _, allowed = _compile(h.app_spec(), policy=policy, granted={ApprovalType.CHANGE_ISOLATION_PROFILE})
    assert allowed.allowed


@pytest.mark.req("FR-15", "T-06")
def test_execution_egress_needs_approval_and_public_targets(h: Any) -> None:
    app = h.app_spec(runtime={"allow_egress": ["api.example.com"]})
    _, denied = _compile(app)
    assert _rules(denied) == {PolicyRule.EGRESS_NOT_APPROVED.value}
    _, allowed = _compile(app, granted={ApprovalType.ALLOW_TARGET_EXTERNAL_SANDBOX})
    assert allowed.allowed


@pytest.mark.req("T-06", "TH-03")
@pytest.mark.parametrize(
    "target",
    [
        "169.254.169.254",
        "http://169.254.169.254/latest",
        "10.0.0.5",
        "192.168.1.10:8080",
        "127.0.0.1",
        "[::1]",
        "localhost",
        "metadata.google.internal",
        "host.docker.internal",
        "printer.local",
    ],
)
def test_forbidden_egress_targets(h: Any, target: str) -> None:
    app = h.app_spec(runtime={"allow_egress": [target]})
    _, decision = _compile(app, granted={ApprovalType.ALLOW_TARGET_EXTERNAL_SANDBOX})
    assert PolicyRule.EGRESS_TARGET_FORBIDDEN.value in _rules(decision)


SERVICE_CASES: list[tuple[str, list[dict[str, Any]], PolicyRule]] = [
    (
        "duplicate",
        [{"name": "a", "role": "backend", "image": "x:1"}, {"name": "a", "role": "backend", "image": "x:1"}],
        PolicyRule.DUPLICATE_SERVICE,
    ),
    ("no-source", [{"name": "a", "role": "backend"}], PolicyRule.SERVICE_SOURCE_MISSING),
    ("floating", [{"name": "a", "role": "backend", "image": "redis:latest"}], PolicyRule.FLOATING_TAG),
    ("untagged", [{"name": "a", "role": "backend", "image": "redis"}], PolicyRule.FLOATING_TAG),
    (
        "context-escape",
        [{"name": "a", "role": "backend", "build_context_ref": "../x"}],
        PolicyRule.BUILD_CONTEXT_ESCAPE,
    ),
    ("context-abs", [{"name": "a", "role": "backend", "build_context_ref": "/etc"}], PolicyRule.BUILD_CONTEXT_ESCAPE),
    (
        "dockerfile-escape",
        [{"name": "a", "role": "backend", "build_context_ref": "app", "dockerfile": "../Dockerfile"}],
        PolicyRule.BUILD_CONTEXT_ESCAPE,
    ),
    (
        "env-interpolation",
        [{"name": "a", "role": "backend", "image": "x:1", "env": {"T": "${GITHUB_TOKEN}"}}],
        PolicyRule.CREDENTIAL_PROPAGATION,
    ),
    (
        "unknown-dependency",
        [{"name": "a", "role": "backend", "image": "x:1", "depends_on": ["ghost"]}],
        PolicyRule.UNKNOWN_SERVICE,
    ),
    (
        "socket-healthcheck",
        [
            {
                "name": "a",
                "role": "backend",
                "image": "x:1",
                "healthcheck": {"kind": "command", "argv": ["curl", "--unix-socket", "/var/run/docker.sock", "x"]},
            }
        ],
        PolicyRule.DOCKER_SOCKET,
    ),
]


@pytest.mark.req("FR-11", "FR-17", "T-05")
@pytest.mark.parametrize(("case", "services", "rule"), SERVICE_CASES, ids=[c[0] for c in SERVICE_CASES])
def test_service_violations(h: Any, case: str, services: list[dict[str, Any]], rule: PolicyRule) -> None:
    app = h.app_spec(services=services, database_service=None, api_service=None)
    _, decision = _compile(app)
    assert not decision.allowed
    assert rule.value in _rules(decision), (case, decision.violations)


@pytest.mark.req("FR-11")
def test_cluster_profile_rejects_builds(h: Any) -> None:
    _, decision = _compile(h.app_spec(runtime={"profile": "cluster"}))
    assert PolicyRule.CLUSTER_BUILD_UNSUPPORTED.value in _rules(decision)


@pytest.mark.req("FR-11")
def test_unknown_role_service_reference(h: Any) -> None:
    _, decision = _compile(h.app_spec(ui_service="web"))
    assert PolicyRule.UNKNOWN_SERVICE.value in _rules(decision)


@pytest.mark.req("FR-11", "T-05")
def test_validate_launch_manifest_detects_tampering(h: Any) -> None:
    manifest, _ = _compile(h.app_spec())
    spoofed = manifest.model_copy(update={"labels": {**manifest.labels, LABEL_RUN_ID: "other-run"}})
    assert PolicyRule.LABEL_SPOOFING.value in _rules(validate_launch_manifest(spoofed))
    foreign = manifest.model_copy(update={"labels": {**manifest.labels, "com.docker.compose.project": "x"}})
    assert PolicyRule.LABEL_SPOOFING.value in _rules(validate_launch_manifest(foreign))
    missing = manifest.model_copy(update={"labels": {}})
    assert PolicyRule.RESERVED_LABEL_MISSING.value in _rules(validate_launch_manifest(missing))
    floating = manifest.model_copy(
        update={"services": [s.model_copy(update={"image": "postgres:latest"}) for s in manifest.services]}
    )
    assert PolicyRule.FLOATING_TAG.value in _rules(validate_launch_manifest(floating))
