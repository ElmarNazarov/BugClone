# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.models.app import PolicyDecision
from bugclone_domain.models.common import ResourceLimits
from bugclone_runner.policy import (
    PolicyRule,
    analyze_compose,
    escapes_snapshot,
    is_floating_image,
    validate_compose_policy,
)


def _svc(**extra: Any) -> dict[str, Any]:
    return {"image": "postgres:16.16-alpine", "mem_limit": "512m", "cpus": 1, "pids_limit": 128, **extra}


def _compose(**svc_extra: Any) -> dict[str, Any]:
    return {"services": {"app": _svc(**svc_extra)}}


def _rules(decision: PolicyDecision) -> set[str]:
    return {v.rule for v in decision.violations}


@pytest.mark.req("FR-11", "T-05")
def test_safe_compose_is_allowed() -> None:
    compose = {
        "services": {
            "db": _svc(volumes=["pgdata:/var/lib/postgresql/data", {"type": "tmpfs", "target": "/tmp"}]),
            "api": _svc(
                image="example/api:1.2.3",
                build={"context": "./api", "dockerfile": "Dockerfile", "args": {"MODE": "test"}},
                env_file=["./api/.env.example"],
                environment={"LOG_LEVEL": "debug"},
                expose=["8080"],
                security_opt=["no-new-privileges:true"],
                network_mode="service:db",
            ),
        },
        "networks": {"default": {"driver": "bridge", "internal": True}},
        "volumes": {"pgdata": {}},
    }
    decision = validate_compose_policy(compose)
    assert decision.allowed, decision.violations
    assert decision.violations == []


DENIALS: list[tuple[str, dict[str, Any], PolicyRule]] = [
    ("privileged", {"privileged": True}, PolicyRule.PRIVILEGED),
    ("docker-sock-short", {"volumes": ["/var/run/docker.sock:/var/run/docker.sock"]}, PolicyRule.DOCKER_SOCKET),
    (
        "docker-sock-long",
        {"volumes": [{"type": "bind", "source": "/run/docker.sock", "target": "/sock"}]},
        PolicyRule.DOCKER_SOCKET,
    ),
    ("docker-npipe", {"volumes": [{"type": "npipe", "source": "x", "target": "y"}]}, PolicyRule.DOCKER_SOCKET),
    ("host-bind-abs", {"volumes": ["/etc:/host-etc:ro"]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-bind-rel", {"volumes": ["./data:/data"]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-bind-home", {"volumes": ["~/.ssh:/root/.ssh"]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-bind-drive", {"volumes": ["C:\\Users:/users"]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-bind-env", {"volumes": ["${HOME}:/home"]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-bind-long", {"volumes": [{"type": "bind", "source": "/srv", "target": "/srv"}]}, PolicyRule.HOST_BIND_MOUNT),
    ("host-network", {"network_mode": "host"}, PolicyRule.HOST_NETWORK),
    ("default-bridge", {"network_mode": "bridge"}, PolicyRule.EXTERNAL_NETWORK),
    ("container-netns", {"network_mode": "container:other"}, PolicyRule.SHARED_NAMESPACE),
    ("host-pid", {"pid": "host"}, PolicyRule.HOST_PID),
    ("host-ipc", {"ipc": "host"}, PolicyRule.HOST_IPC),
    ("host-uts", {"uts": "host"}, PolicyRule.HOST_UTS),
    ("host-userns", {"userns_mode": "host"}, PolicyRule.HOST_USERNS),
    ("host-cgroup", {"cgroup": "host"}, PolicyRule.HOST_CGROUP),
    ("shared-pid", {"pid": "container:x"}, PolicyRule.SHARED_NAMESPACE),
    ("cap-add", {"cap_add": ["SYS_ADMIN"]}, PolicyRule.CAP_ADD),
    ("devices", {"devices": ["/dev/kvm:/dev/kvm"]}, PolicyRule.DEVICES),
    ("gpus", {"gpus": "all"}, PolicyRule.DEVICES),
    (
        "device-reservation",
        {"deploy": {"resources": {"reservations": {"devices": [{"capabilities": ["gpu"]}]}}}},
        PolicyRule.DEVICES,
    ),
    ("apparmor-unconfined", {"security_opt": ["apparmor:unconfined"]}, PolicyRule.SECURITY_OPT),
    ("seccomp-unconfined", {"security_opt": ["seccomp=unconfined"]}, PolicyRule.SECURITY_OPT),
    ("nnp-off", {"security_opt": ["no-new-privileges:false"]}, PolicyRule.SECURITY_OPT),
    ("custom-seccomp", {"security_opt": ["seccomp=/x.json"]}, PolicyRule.SECURITY_OPT),
    ("sysctls", {"sysctls": {"net.ipv4.ip_forward": 1}}, PolicyRule.SYSCTLS),
    ("ports", {"ports": ["8080:8080"]}, PolicyRule.PUBLISHED_PORTS),
    ("volumes-from", {"volumes_from": ["other"]}, PolicyRule.VOLUMES_FROM),
    ("external-links", {"external_links": ["redis_1:redis"]}, PolicyRule.EXTERNAL_LINK),
    ("build-escape-str", {"build": "../outside"}, PolicyRule.BUILD_CONTEXT_ESCAPE),
    ("build-escape-abs", {"build": {"context": "/abs/path"}}, PolicyRule.BUILD_CONTEXT_ESCAPE),
    ("build-remote", {"build": {"context": "https://github.com/x/y.git"}}, PolicyRule.BUILD_CONTEXT_ESCAPE),
    (
        "dockerfile-escape",
        {"build": {"context": "api", "dockerfile": "../../Dockerfile"}},
        PolicyRule.BUILD_CONTEXT_ESCAPE,
    ),
    (
        "additional-context-escape",
        {"build": {"context": ".", "additional_contexts": {"x": "../../secrets"}}},
        PolicyRule.BUILD_CONTEXT_ESCAPE,
    ),
    ("build-ssh", {"build": {"context": ".", "ssh": ["default"]}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("build-secrets", {"build": {"context": ".", "secrets": ["npmrc"]}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("build-network-host", {"build": {"context": ".", "network": "host"}}, PolicyRule.BUILD_PRIVILEGE),
    ("build-privileged", {"build": {"context": ".", "privileged": True}}, PolicyRule.BUILD_PRIVILEGE),
    (
        "build-arg-env",
        {"build": {"context": ".", "args": {"TOKEN": "${GITHUB_TOKEN}"}}},
        PolicyRule.CREDENTIAL_PROPAGATION,
    ),
    ("build-arg-passthrough", {"build": {"context": ".", "args": ["NPM_TOKEN"]}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("env-file-escape", {"env_file": ["../../.env"]}, PolicyRule.ENV_FILE_ESCAPE),
    ("env-file-abs", {"env_file": [{"path": "/etc/environment"}]}, PolicyRule.ENV_FILE_ESCAPE),
    ("env-passthrough-dict", {"environment": {"AWS_SECRET_ACCESS_KEY": None}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("env-passthrough-list", {"environment": ["AWS_PROFILE"]}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("env-interpolation", {"environment": {"TOKEN": "${GITHUB_TOKEN}"}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("host-gateway", {"extra_hosts": ["host.docker.internal:host-gateway"]}, PolicyRule.HOST_GATEWAY),
    ("log-driver", {"logging": {"driver": "syslog"}}, PolicyRule.LOGGING_DRIVER),
    ("label-spoof", {"labels": {"org.bugclone.runtime_id": "other"}}, PolicyRule.LABEL_SPOOFING),
    ("managed-label-spoof", {"labels": ["io.bugclone.managed=true"]}, PolicyRule.LABEL_SPOOFING),
    ("oci-runtime", {"runtime": "kata-unsafe"}, PolicyRule.OCI_RUNTIME),
    ("oom-kill-disable", {"oom_kill_disable": True}, PolicyRule.RESOURCE_SAFETY),
    ("cgroup-parent", {"cgroup_parent": "/system.slice"}, PolicyRule.RESOURCE_SAFETY),
    ("extends-escape", {"extends": {"file": "../base.yml", "service": "x"}}, PolicyRule.FILE_REFERENCE_ESCAPE),
]


@pytest.mark.req("FR-11", "T-05", "TH-03", "G-02")
@pytest.mark.parametrize(("case", "extra", "rule"), DENIALS, ids=[d[0] for d in DENIALS])
def test_service_level_denials(case: str, extra: dict[str, Any], rule: PolicyRule) -> None:
    decision = validate_compose_policy(_compose(**extra))
    assert not decision.allowed
    assert rule.value in _rules(decision), (case, decision.violations)
    assert all(v.field.startswith("services.app") for v in decision.violations)


TOP_LEVEL: list[tuple[str, dict[str, Any], PolicyRule]] = [
    ("external-network", {"networks": {"ext": {"external": True}}}, PolicyRule.EXTERNAL_NETWORK),
    ("network-driver", {"networks": {"n": {"driver": "macvlan"}}}, PolicyRule.NETWORK_DRIVER),
    ("network-driver-opts", {"networks": {"n": {"driver_opts": {"a": "b"}}}}, PolicyRule.NETWORK_DRIVER),
    ("external-volume", {"volumes": {"v": {"external": True}}}, PolicyRule.EXTERNAL_VOLUME),
    ("volume-driver", {"volumes": {"v": {"driver": "nfs"}}}, PolicyRule.EXTERNAL_VOLUME),
    (
        "volume-bind-opts",
        {"volumes": {"v": {"driver_opts": {"type": "none", "o": "bind", "device": "/srv"}}}},
        PolicyRule.HOST_BIND_MOUNT,
    ),
    ("secret-file-escape", {"secrets": {"s": {"file": "/home/u/.aws/credentials"}}}, PolicyRule.FILE_REFERENCE_ESCAPE),
    ("secret-env", {"secrets": {"s": {"environment": "GITHUB_TOKEN"}}}, PolicyRule.CREDENTIAL_PROPAGATION),
    ("config-escape", {"configs": {"c": {"file": "../../x.conf"}}}, PolicyRule.FILE_REFERENCE_ESCAPE),
    ("include-escape", {"include": ["../other/compose.yaml"]}, PolicyRule.FILE_REFERENCE_ESCAPE),
    ("network-label-spoof", {"networks": {"n": {"labels": {"org.bugclone.run_id": "x"}}}}, PolicyRule.LABEL_SPOOFING),
    (
        "volume-managed-spoof",
        {"volumes": {"v": {"labels": {"io.bugclone.managed": "true"}}}},
        PolicyRule.LABEL_SPOOFING,
    ),
]


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize(("case", "extra", "rule"), TOP_LEVEL, ids=[d[0] for d in TOP_LEVEL])
def test_top_level_denials(case: str, extra: dict[str, Any], rule: PolicyRule) -> None:
    compose = {"services": {"app": _svc()}, **extra}
    decision = validate_compose_policy(compose)
    assert not decision.allowed
    assert rule.value in _rules(decision), (case, decision.violations)


@pytest.mark.req("FR-11", "T-05")
def test_all_violations_reported_at_once() -> None:
    decision = validate_compose_policy(
        _compose(privileged=True, network_mode="host", pid="host", cap_add=["NET_ADMIN"], ports=["80:80"])
    )
    assert {"privileged", "host_network", "host_pid", "cap_add", "published_ports"} <= _rules(decision)


@pytest.mark.req("FR-11", "T-05")
@pytest.mark.parametrize("doc", [None, [], {"services": {}}, {"services": {"a": "not-a-map"}}, {"services": []}])
def test_invalid_documents_denied(doc: Any) -> None:
    decision = validate_compose_policy(doc)
    assert not decision.allowed
    assert _rules(decision) == {PolicyRule.INVALID_COMPOSE.value}


@pytest.mark.req("FR-16", "NFR-06")
def test_missing_limits_are_auto_filled_with_warning() -> None:
    compose = {"services": {"app": {"image": "redis:7.4.1"}, "web": _svc()}}
    report = analyze_compose(compose, limits=ResourceLimits(cpu_cores=2, memory_mib=1024, pids=256))
    assert report.decision.allowed
    app = report.normalized["services"]["app"]
    assert app["mem_limit"] == "1024m"
    assert app["cpus"] == 2
    assert app["pids_limit"] == 256
    assert report.normalized["services"]["web"]["mem_limit"] == "512m"
    warnings = [(w.rule, w.field) for w in report.warnings]
    assert (PolicyRule.MISSING_RESOURCE_LIMITS.value, "services.app") in warnings
    assert all(f != "services.web" for _, f in warnings)
    assert "mem_limit" not in compose["services"]["app"], "input must not be mutated"


@pytest.mark.req("FR-16", "NFR-06")
def test_deploy_limits_count_as_limits() -> None:
    compose = {
        "services": {
            "app": {
                "image": "redis:7.4.1",
                "deploy": {"resources": {"limits": {"memory": "1g", "cpus": "1", "pids": 64}}},
            }
        }
    }
    report = analyze_compose(compose)
    assert report.warnings == []


@pytest.mark.req("FR-17", "T-05")
@pytest.mark.parametrize("image", ["redis", "redis:latest", "ghcr.io/acme/app", "localhost:5000/app"])
def test_floating_tags_warn_but_allow(image: str) -> None:
    report = analyze_compose(_compose(image=image))
    assert report.decision.allowed
    assert PolicyRule.FLOATING_TAG.value in {w.rule for w in report.warnings}


@pytest.mark.req("FR-17")
@pytest.mark.parametrize(
    ("image", "floating"),
    [
        ("redis:7.4.1", False),
        ("redis@sha256:" + "a" * 64, False),
        ("localhost:5000/app:1.0", False),
        ("localhost:5000/app", True),
        ("app:latest", True),
    ],
)
def test_is_floating_image(image: str, floating: bool) -> None:
    assert is_floating_image(image) is floating


@pytest.mark.req("FR-11")
def test_container_name_removed_from_normalized() -> None:
    report = analyze_compose(_compose(container_name="fixed"))
    assert report.decision.allowed
    assert "container_name" not in report.normalized["services"]["app"]
    assert PolicyRule.CONTAINER_NAME.value in {w.rule for w in report.warnings}


@pytest.mark.req("FR-11", "T-05")
def test_compose_dir_is_respected_for_relative_paths() -> None:
    compose = {"services": {"app": _svc(build={"context": "../api"})}}
    assert analyze_compose(compose, compose_dir="deploy").decision.allowed
    assert not analyze_compose(compose, compose_dir=".").decision.allowed


@pytest.mark.req("FR-11")
@pytest.mark.parametrize(
    ("path", "base", "escapes"),
    [
        ("api", ".", False),
        ("./api/../web", ".", False),
        ("..", ".", True),
        ("../x", "sub", False),
        ("../../x", "sub", True),
        ("/abs", ".", True),
        ("\\\\server\\share", ".", True),
        ("C:/x", ".", True),
        ("~/x", ".", True),
        ("${HOME}", ".", True),
        ("git@github.com:x/y.git", ".", True),
        ("", ".", True),
    ],
)
def test_escapes_snapshot(path: str, base: str, escapes: bool) -> None:
    assert escapes_snapshot(path, base) is escapes


@pytest.mark.req("FR-11")
def test_reserved_labels_allowed_for_launcher_documents() -> None:
    compose = _compose(labels={"org.bugclone.runtime_id": "x"})
    assert not analyze_compose(compose).decision.allowed
    assert analyze_compose(compose, allow_reserved_labels=True).decision.allowed
