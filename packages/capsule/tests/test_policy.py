# SPDX-License-Identifier: Apache-2.0
"""Capsule defense-in-depth policy: forbidden launch settings (FR-11) and verdict claims (TH-17)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_capsule.policy import MIN_VERIFIED_REPLAYS, claims_problem, launch_template_findings
from bugclone_domain.enums import Verdict
from bugclone_domain.models.capsule import CapsuleVerification


@pytest.mark.req("T-16", "FR-11")
def test_string_volumes_host_paths_are_flagged() -> None:
    doc = {
        "services": {
            "api": {
                "volumes": [
                    "/srv/data:/data",
                    "~/cache:/cache",
                    "./src:/app",
                    "C:/x",
                    "\\\\host\\share:/mnt",
                    "named-volume:/data",
                    "anonymous",
                    "cache:/var/run/docker.sock",
                ]
            }
        }
    }
    assert launch_template_findings(doc) == [
        "/services/api/volumes/0",
        "/services/api/volumes/1",
        "/services/api/volumes/2",
        "/services/api/volumes/3",
        "/services/api/volumes/4",
        "/services/api/volumes/7",
    ]


@pytest.mark.req("T-16", "FR-11")
def test_dict_and_non_string_volumes() -> None:
    volumes: list[Any] = [
        {"type": "bind", "source": "data", "target": "/data"},
        {"type": "volume", "source": "/abs/host", "target": "/x"},
        {"type": "volume", "source": "pgdata", "target": "/var/lib/postgresql"},
        {"type": "volume", "source": "run/docker.sock", "target": "/s"},
        {"type": "tmpfs", "target": "/tmp"},
        42,
        None,
    ]
    # The socket path is reported both as a host mount and as the string leaf that names it.
    assert launch_template_findings({"volumes": volumes}) == [
        "/volumes/0",
        "/volumes/1",
        "/volumes/3",
        "/volumes/3/source",
    ]


@pytest.mark.req("T-16", "FR-11")
def test_forbidden_settings_are_located_without_values() -> None:
    doc = {
        "services": [
            {
                "privileged": True,
                "pid": "host",
                "ipc": "private",
                "network_mode": "bridge",
                "cap_add": ["SYS_ADMIN"],
                "devices": [],
                "security_opt": ["seccomp=unconfined"],
                "environment": {"SOCK": "/var/run/docker.sock"},
                "volumes": "not-a-list",
            },
            {"privileged": False, "userns_mode": "host", "security_opt": ["no-new-privileges"], "cgroup": 1},
        ]
    }
    findings = launch_template_findings(doc)
    assert findings == [
        "/services/0/cap_add",
        "/services/0/environment/SOCK",
        "/services/0/pid",
        "/services/0/privileged",
        "/services/0/security_opt",
        "/services/1/userns_mode",
    ]
    assert all("SYS_ADMIN" not in f and "seccomp" not in f for f in findings)


@pytest.mark.req("T-16", "FR-11")
def test_top_level_docker_socket_string_and_clean_documents() -> None:
    assert launch_template_findings("/var/run/docker.sock") == ["/"]
    assert launch_template_findings(["ok", "docker.sock"]) == ["/1"]
    assert launch_template_findings({"services": {"api": {"image": "api:1", "volumes": ["data:/d"]}}}) == []
    assert launch_template_findings(None) == []


def _v(matched: int, total: int, negative: str = "PASS") -> CapsuleVerification:
    return CapsuleVerification(matched_replays=matched, total_replays=total, negative_control=negative)  # type: ignore[arg-type]


@pytest.mark.req("T-16", "TH-17")
def test_claims_problem_enforces_verification_gate() -> None:
    assert MIN_VERIFIED_REPLAYS == 3
    verified = Verdict.VERIFIED_REPRODUCTION
    assert claims_problem(verified, _v(3, 3)) is None
    assert claims_problem(verified, _v(5, 5)) is None
    assert claims_problem(Verdict.VERIFIED_REPRODUCTION, _v(4, 3)) == "matched replays exceed total replays"
    for verification in (_v(2, 2), _v(3, 4), _v(3, 3, "FAIL"), _v(3, 3, "NOT_RUN")):
        assert claims_problem(verified, verification) == (
            "VERIFIED_REPRODUCTION requires >=3/3 matched replays and a passing negative control"
        )
    other = next(v for v in Verdict if v is not verified)
    assert claims_problem(other, _v(0, 3, "NOT_RUN")) is None
    assert claims_problem(other, _v(2, 1)) == "matched replays exceed total replays"
