# SPDX-License-Identifier: Apache-2.0
"""Deny and validation branches of the launch policy (FR-11, T-05, TH-03) that the main policy tests skip."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_domain.enums import RunProfile
from bugclone_domain.models.app import LaunchManifest, PolicyDecision
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.policy import (
    PolicyRule,
    analyze_compose,
    compile_launch_manifest,
    validate_compose_policy,
    validate_launch_manifest,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ALL_PROFILES = [RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED, RunProfile.CLUSTER]


def _svc(**extra: Any) -> dict[str, Any]:
    return {"image": "postgres:16.16-alpine", "mem_limit": "512m", "cpus": 1, "pids_limit": 128, **extra}


def _compose(**svc_extra: Any) -> dict[str, Any]:
    return {"services": {"app": _svc(**svc_extra)}}


def _pairs(decision: PolicyDecision) -> set[tuple[str, str]]:
    return {(v.rule, v.field) for v in decision.violations}


def _proxy(target: str, port: int | None = None) -> FaultProfile:
    data: dict[str, Any] = {"target_service": target, "seed": 1, "scenarios": [{"kind": "delay", "delay_ms": 5}]}
    if port is not None:
        data["port"] = port
    return FaultProfile.model_validate(data)


def _compile(app: Any, proxies: list[FaultProfile] | None = None) -> tuple[LaunchManifest, PolicyDecision]:
    return compile_launch_manifest(
        app,
        project_id="prj-1",
        run_id="run-1",
        policy=ProjectPolicy(allowed_profiles=ALL_PROFILES),
        granted=set(),
        now=NOW,
        fault_proxies=proxies or [],
    )


# ------------------------------------------------------------------------------- compose: top level
TOP_LEVEL_DENIED: list[tuple[str, dict[str, Any], set[tuple[str, str]]]] = [
    ("networks-list", {"networks": ["n"]}, {("invalid_compose", "networks")}),
    ("volumes-list", {"volumes": ["v"]}, {("invalid_compose", "volumes")}),
    (
        "volume-opts-plain",
        {"volumes": {"v": {"driver_opts": {"size": "1g"}}}},
        {("external_volume", "volumes.v.driver_opts")},
    ),
    (
        "volume-opts-device-only",
        {"volumes": {"v": {"driver_opts": {"device": "tmpfs"}}}},
        {("host_bind_mount", "volumes.v.driver_opts")},
    ),
    ("secret-external", {"secrets": {"s": {"external": True}}}, {("credential_propagation", "secrets.s")}),
    ("config-external", {"configs": {"c": {"external": True}}}, {("credential_propagation", "configs.c")}),
    ("include-scalar-escape", {"include": "../other.yaml"}, {("file_reference_escape", "include[0]")}),
    (
        "include-dict-path-escape",
        {"include": [{"path": "/abs/compose.yaml"}]},
        {("file_reference_escape", "include[0]")},
    ),
    (
        "include-dict-path-list-escape",
        {"include": [{"path": ["ok.yaml", "../escape.yaml"]}]},
        {("file_reference_escape", "include[0]")},
    ),
    (
        "include-env-file-escape",
        {"include": [{"path": "ok.yaml", "env_file": "~/.env"}]},
        {("file_reference_escape", "include[0]")},
    ),
    (
        "include-project-directory-escape",
        {"include": [{"path": "ok.yaml", "project_directory": "../.."}]},
        {("file_reference_escape", "include[0]")},
    ),
    (
        "network-label-list-spoof",
        {"networks": {"n": {"labels": ["org.bugclone.run_id=x"]}}},
        {("label_spoofing", "networks.n.labels")},
    ),
]


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize(("case", "extra", "expected"), TOP_LEVEL_DENIED, ids=[c[0] for c in TOP_LEVEL_DENIED])
def test_top_level_deny_branches(case: str, extra: dict[str, Any], expected: set[tuple[str, str]]) -> None:
    decision = validate_compose_policy({"services": {"app": _svc()}, **extra})
    assert not decision.allowed, case
    assert _pairs(decision) == expected, (case, decision.violations)


TOP_LEVEL_ALLOWED: list[tuple[str, dict[str, Any]]] = [
    ("network-entry-null", {"networks": {"n": None}}),
    ("network-entry-scalar", {"networks": {"n": "bridge"}}),
    ("volume-entry-null", {"volumes": {"v": None}}),
    ("volume-driver-local", {"volumes": {"v": {"driver": "local"}}}),
    ("volume-opts-not-a-dict", {"volumes": {"v": {"driver_opts": "ignored"}}}),
    ("secrets-not-a-dict", {"secrets": ["s"]}),
    ("secret-entry-not-a-dict", {"secrets": {"s": "inline"}}),
    ("secret-file-inside", {"secrets": {"s": {"file": "./secrets/fake.txt"}}}),
    ("config-entry-not-a-dict", {"configs": {"c": None}}),
    ("include-scalar-inside", {"include": "sub/compose.yaml"}),
    (
        "include-dict-inside",
        {"include": [{"path": ["a.yaml", "b.yaml"], "env_file": ["a.env"], "project_directory": "sub"}]},
    ),
    ("include-dict-null-project-directory", {"include": [{"path": "a.yaml", "project_directory": None}]}),
    ("include-entry-neither-str-nor-dict", {"include": [42]}),
    ("non-reserved-labels", {"networks": {"n": {"labels": {"com.example.team": "qa"}}}}),
    ("non-reserved-label-list", {"volumes": {"v": {"labels": ["com.example.team=qa"]}}}),
]


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize(("case", "extra"), TOP_LEVEL_ALLOWED, ids=[c[0] for c in TOP_LEVEL_ALLOWED])
def test_top_level_allowed_branches(case: str, extra: dict[str, Any]) -> None:
    decision = validate_compose_policy({"services": {"app": _svc()}, **extra})
    assert decision.allowed, (case, decision.violations)
    assert decision.violations == []


@pytest.mark.req("FR-11", "T-05")
def test_include_resolves_against_compose_dir() -> None:
    compose = {"services": {"app": _svc()}, "include": [{"path": "../shared/compose.yaml"}]}
    assert analyze_compose(compose, compose_dir="deploy").decision.allowed
    assert not analyze_compose(compose, compose_dir=".").decision.allowed


# --------------------------------------------------------------------------------- compose: service
F = "services.app"
SERVICE_DENIED: list[tuple[str, dict[str, Any], set[tuple[str, str]]]] = [
    (
        "extra-hosts-host-docker-internal",
        {"extra_hosts": ["host.docker.internal:10.0.0.1"]},
        {("host_gateway", f"{F}.extra_hosts[0]")},
    ),
    (
        "extra-hosts-dict-host-gateway",
        {"extra_hosts": {"gw": "host-gateway"}},
        {("host_gateway", f"{F}.extra_hosts[0]"), ("host_gateway", f"{F}.extra_hosts.gw")},
    ),
    ("network-mode-unsupported", {"network_mode": "macvlan0"}, {("external_network", f"{F}.network_mode")}),
    ("network-mode-default", {"network_mode": "default"}, {("external_network", f"{F}.network_mode")}),
    ("ipc-container", {"ipc": "container:other"}, {("shared_namespace", f"{F}.ipc")}),
    ("uts-container", {"uts": "container:other"}, {("shared_namespace", f"{F}.uts")}),
    ("mount-entry-int", {"volumes": [42]}, {("invalid_compose", f"{F}.volumes[0]")}),
    (
        "mount-long-volume-host-source",
        {"volumes": [{"type": "volume", "source": "/srv/data", "target": "/data"}]},
        {("host_bind_mount", f"{F}.volumes[0]")},
    ),
    (
        "mount-long-default-type-host-source",
        {"volumes": [{"source": "./data", "target": "/data"}]},
        {("host_bind_mount", f"{F}.volumes[0]")},
    ),
    (
        "mount-long-cluster-type",
        {"volumes": [{"type": "cluster", "source": "x", "target": "/x"}]},
        {("host_bind_mount", f"{F}.volumes[0]")},
    ),
    (
        "mount-long-image-type",
        {"volumes": [{"type": "image", "source": "busybox:1.37", "target": "/x"}]},
        {("host_bind_mount", f"{F}.volumes[0]")},
    ),
    (
        "mount-long-socket-target",
        {"volumes": [{"type": "volume", "source": "v", "target": "/var/run/docker.sock"}]},
        {("docker_socket", f"{F}.volumes[0]")},
    ),
    ("build-not-a-dict", {"build": 42}, {("invalid_compose", f"{F}.build")}),
    (
        "dockerfile-inline-socket",
        {"build": {"context": ".", "dockerfile_inline": "FROM scratch\nVOLUME /var/run/docker.sock"}},
        {("docker_socket", f"{F}.build.dockerfile_inline")},
    ),
    (
        "additional-contexts-list-escape",
        {"build": {"context": ".", "additional_contexts": ["extra=../../outside"]}},
        {("build_context_escape", f"{F}.build.additional_contexts.0")},
    ),
    (
        "additional-contexts-url",
        {"build": {"context": ".", "additional_contexts": {"remote": "https://example.com/ctx.git"}}},
        {("build_context_escape", f"{F}.build.additional_contexts.remote")},
    ),
    (
        "env-list-without-equals",
        {"environment": ["A=1", "SECRET"]},
        {("credential_propagation", f"{F}.environment[1]")},
    ),
    (
        "env-list-interpolation",
        {"environment": ["A=1", "TOKEN=${HOST_TOKEN}"]},
        {("credential_propagation", f"{F}.environment[1]")},
    ),
    (
        "env-list-bare-dollar",
        {"environment": ["TOKEN=$HOST_TOKEN"]},
        {("credential_propagation", f"{F}.environment[0]")},
    ),
]


@pytest.mark.req("FR-11", "T-05", "TH-03", "G-02")
@pytest.mark.parametrize(("case", "extra", "expected"), SERVICE_DENIED, ids=[c[0] for c in SERVICE_DENIED])
def test_service_deny_branches(case: str, extra: dict[str, Any], expected: set[tuple[str, str]]) -> None:
    decision = validate_compose_policy(_compose(**extra))
    assert _pairs(decision) == expected, (case, decision.violations)
    assert decision.allowed is (not expected)


SERVICE_ALLOWED: list[tuple[str, dict[str, Any]]] = [
    ("extra-hosts-plain-list", {"extra_hosts": ["db.example.test:10.0.0.2"]}),
    ("extra-hosts-plain-dict", {"extra_hosts": {"db.example.test": "10.0.0.2"}}),
    ("network-mode-none", {"network_mode": "none"}),
    ("network-mode-service", {"network_mode": "service:db"}),
    ("ipc-private", {"ipc": "private"}),
    ("pid-unset-uts-shareable", {"uts": "", "ipc": "shareable"}),
    ("anonymous-volume", {"volumes": ["/var/lib/data"]}),
    ("named-volume-short", {"volumes": ["pgdata:/var/lib/postgresql/data:ro"]}),
    ("named-volume-long", {"volumes": [{"type": "volume", "source": "pgdata", "target": "/data"}]}),
    ("anonymous-volume-long", {"volumes": [{"type": "volume", "target": "/data"}]}),
    ("tmpfs-long", {"volumes": [{"type": "tmpfs", "target": "/tmp"}]}),
    ("build-string-inside", {"build": "./api"}),
    ("dockerfile-inline-benign", {"build": {"context": ".", "dockerfile_inline": "FROM scratch"}}),
    (
        "additional-contexts-refs",
        {
            "build": {
                "context": ".",
                "additional_contexts": {
                    "base": "docker-image://alpine:3.20",
                    "svc": "service:db",
                    "stage": "target:builder",
                    "local": "./vendor",
                },
            }
        },
    ),
    ("additional-contexts-list-inside", {"build": {"context": ".", "additional_contexts": ["extra=./vendor"]}}),
    ("build-network-none", {"build": {"context": ".", "network": "none"}}),
    ("env-list-literal", {"environment": ["A=1", "B=two words"]}),
    ("env-scalar-literal", {"environment": "A=1"}),
]


@pytest.mark.req("FR-11", "T-05", "TH-03")
def test_extra_hosts_dict_key_host_docker_internal_matches_list_form() -> None:
    # The mapping form gets the same check as the list form: a host.docker.internal key is denied
    # like the list entry 'host.docker.internal:IP'.
    as_list = validate_compose_policy(_compose(extra_hosts=["host.docker.internal:10.0.0.1"]))
    as_dict = validate_compose_policy(_compose(extra_hosts={"host.docker.internal": "10.0.0.1"}))
    assert _pairs(as_list) == {("host_gateway", f"{F}.extra_hosts[0]")}
    assert not as_dict.allowed, as_dict.violations
    assert PolicyRule.HOST_GATEWAY.value in {v.rule for v in as_dict.violations}
    assert ("host_gateway", f"{F}.extra_hosts.host.docker.internal") in _pairs(as_dict)
    upper = validate_compose_policy(_compose(extra_hosts={"HOST.Docker.Internal": "10.0.0.1"}))
    assert ("host_gateway", f"{F}.extra_hosts.HOST.Docker.Internal") in _pairs(upper)


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize(("case", "extra"), SERVICE_ALLOWED, ids=[c[0] for c in SERVICE_ALLOWED])
def test_service_allowed_branches(case: str, extra: dict[str, Any]) -> None:
    decision = validate_compose_policy(_compose(**extra))
    assert decision.allowed, (case, decision.violations)
    assert decision.violations == []


@pytest.mark.req("FR-16", "NFR-06")
@pytest.mark.parametrize(
    "deploy",
    [{"resources": {"limits": ["1g"]}}, {"resources": {"limits": None}}, {"resources": {}}, "not-a-mapping"],
    ids=["limits-list", "limits-null", "no-limits", "deploy-scalar"],
)
def test_malformed_deploy_limits_are_auto_filled(deploy: Any) -> None:
    report = analyze_compose({"services": {"app": {"image": "redis:7.4.1", "deploy": deploy}}})
    assert report.decision.allowed, report.decision.violations
    app = report.normalized["services"]["app"]
    assert {"mem_limit", "cpus", "pids_limit"} <= set(app)
    assert [(w.rule, w.field) for w in report.warnings] == [(PolicyRule.MISSING_RESOURCE_LIMITS.value, "services.app")]


# --------------------------------------------------------------------------------------- manifests
@pytest.mark.req("FR-11", "TH-03")
def test_manifest_image_mentioning_engine_socket_is_denied(h: Any) -> None:
    app = h.app_spec(
        services=[{"name": "db", "role": "target_database", "image": "evil/docker.sock:1.0"}], api_service=None
    )
    _, decision = _compile(app)
    assert not decision.allowed
    assert _pairs(decision) == {("docker_socket", "services.db.image")}


@pytest.mark.req("FR-11", "TH-03")
def test_fault_proxy_on_unknown_service_is_denied(h: Any) -> None:
    manifest, decision = _compile(h.app_spec(), [_proxy("ghost")])
    assert _pairs(decision) == {("unknown_service", "fault_proxies[0].target_service")}
    assert manifest.fault_proxies == []


@pytest.mark.req("FR-11", "TH-03")
def test_duplicate_fault_proxy_on_one_service_is_denied(h: Any) -> None:
    manifest, decision = _compile(h.app_spec(), [_proxy("db"), _proxy("db", port=5433)])
    assert _pairs(decision) == {("fault_proxy_invalid", "fault_proxies[1]")}
    assert [p.target_service for p in manifest.fault_proxies] == ["db"]


@pytest.mark.req("FR-11", "TH-03")
def test_fault_proxy_without_any_port_is_denied(h: Any) -> None:
    app = h.app_spec(
        services=[{"name": "db", "role": "target_database", "image": "postgres:16.16-alpine"}], api_service=None
    )
    _, denied = _compile(app, [_proxy("db")])
    assert _pairs(denied) == {("fault_proxy_invalid", "fault_proxies[0].port")}
    manifest, allowed = _compile(app, [_proxy("db", port=5432)])
    assert allowed.allowed, allowed.violations
    assert len(manifest.fault_proxies) == 1


@pytest.mark.req("FR-11", "TH-03")
def test_fault_proxy_on_cluster_profile_is_denied(h: Any) -> None:
    _, decision = _compile(h.app_spec(runtime={"profile": "cluster"}), [_proxy("db")])
    assert ("fault_proxy_invalid", "fault_proxies[0]") in _pairs(decision)


@pytest.mark.req("FR-11", "TH-03")
def test_fault_proxy_on_held_composite_service_is_denied(h: Any) -> None:
    services = [s.model_dump(mode="json") for s in h.app_spec().services]
    services[1]["healthcheck"] = {"kind": "none"}
    services.append(
        {"name": "cache", "role": "cache", "image": "redis:7.4-alpine", "healthcheck": {"kind": "redis_ready"}}
    )
    composite = {
        "stores": [{"service": "db", "schema_ref": "db/schema.sql"}, {"service": "cache"}],
        "logical_entity_map_ref": "bugclone/entity-map.json",
        "fixture_set_ref": "bugclone/fixture-set.json",
    }
    manifest, decision = _compile(h.app_spec(services=services, composite=composite), [_proxy("api")])
    assert _pairs(decision) == {("fault_proxy_invalid", "fault_proxies[0]")}
    assert manifest.held_services == []
    _, store_proxy = _compile(h.app_spec(services=services, composite=composite), [_proxy("db")])
    assert store_proxy.allowed, store_proxy.violations


def _valid_manifest(h: Any) -> LaunchManifest:
    manifest, decision = _compile(h.app_spec())
    assert decision.allowed, decision.violations
    assert validate_launch_manifest(manifest).allowed
    return manifest


@pytest.mark.req("FR-11", "TH-03")
def test_revalidation_denies_non_isolated_network(h: Any) -> None:
    manifest = _valid_manifest(h)
    tampered = manifest.model_copy(update={"runtime": manifest.runtime.model_copy(update={"network": "bridge"})})
    decision = validate_launch_manifest(tampered)
    assert _pairs(decision) == {("network_not_isolated", "runtime.network")}


@pytest.mark.req("FR-11", "TH-03")
@pytest.mark.parametrize("target", ["169.254.169.254", "localhost:8080", "db.internal", "[fe80::1]"])
def test_revalidation_denies_forbidden_egress_target(h: Any, target: str) -> None:
    manifest = _valid_manifest(h)
    egress = ["api.example.com", target]
    tampered = manifest.model_copy(update={"runtime": manifest.runtime.model_copy(update={"allow_egress": egress})})
    decision = validate_launch_manifest(tampered)
    assert _pairs(decision) == {("egress_target_forbidden", "runtime.allow_egress[1]")}


@pytest.mark.req("FR-11", "TH-03")
def test_revalidation_accepts_public_egress_target(h: Any) -> None:
    manifest = _valid_manifest(h)
    egress = ["https://api.example.com/v1", "93.184.216.34:443"]
    tampered = manifest.model_copy(update={"runtime": manifest.runtime.model_copy(update={"allow_egress": egress})})
    assert validate_launch_manifest(tampered).allowed


@pytest.mark.req("FR-11", "TH-03")
def test_revalidation_rechecks_fault_proxies(h: Any) -> None:
    manifest = _valid_manifest(h)
    tampered = manifest.model_copy(update={"fault_proxies": [_proxy("ghost")]})
    decision = validate_launch_manifest(tampered)
    assert _pairs(decision) == {("unknown_service", "fault_proxies[0].target_service")}
