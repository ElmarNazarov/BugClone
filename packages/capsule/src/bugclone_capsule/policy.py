# SPDX-License-Identifier: Apache-2.0
"""Defense-in-depth checks shared by build and inspection.

The authoritative launch policy lives in ``bugclone_runner.validate_compose_policy`` (FR-11). The
capsule library additionally refuses to *package* or *accept* a replay launch template carrying
obviously dangerous settings, and refuses verdict claims that contradict the verification gate
(TH-17: VERIFIED only with >=3/3 matched fresh replays and a passing negative control).
"""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import Verdict
from bugclone_domain.models.capsule import CapsuleVerification

_HOST_NAMESPACE_KEYS = frozenset({"network_mode", "pid", "ipc", "uts", "userns_mode", "cgroup"})
_NON_EMPTY_FORBIDDEN = frozenset({"cap_add", "devices", "device_cgroup_rules"})
MIN_VERIFIED_REPLAYS = 3


def _is_host_mount(vol: Any) -> bool:
    if isinstance(vol, str):
        src = vol.split(":", 1)[0] if ":" in vol else ""
        return src.startswith(("/", "~", ".", "\\")) or (len(src) == 1 and src.isalpha()) or "docker.sock" in vol
    if isinstance(vol, dict):
        if vol.get("type") == "bind":
            return True
        src = str(vol.get("source", ""))
        return src.startswith(("/", "~", ".", "\\")) or "docker.sock" in src
    return False


def launch_template_findings(doc: Any) -> list[str]:
    """JSON-pointer-like locations of forbidden launch settings. Values are never reported."""
    found: set[str] = set()

    def walk(node: Any, where: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                k = str(key)
                loc = f"{where}/{k}"
                if k == "privileged" and value is True:
                    found.add(loc)
                elif k in _HOST_NAMESPACE_KEYS and isinstance(value, str) and value.startswith("host"):
                    found.add(loc)
                elif k in _NON_EMPTY_FORBIDDEN and value:
                    found.add(loc)
                elif k == "security_opt" and isinstance(value, list) and any("unconfined" in str(v) for v in value):
                    found.add(loc)
                else:
                    if k == "volumes" and isinstance(value, list):
                        for idx, vol in enumerate(value):
                            if _is_host_mount(vol):
                                found.add(f"{loc}/{idx}")
                    walk(value, loc)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                walk(item, f"{where}/{idx}")
        elif isinstance(node, str) and "docker.sock" in node:
            found.add(where or "/")

    walk(doc, "")
    return sorted(found)


def claims_problem(verdict: Verdict, verification: CapsuleVerification) -> str | None:
    """Why the verdict contradicts the recorded verification counts, or ``None``."""
    v = verification
    if v.matched_replays > v.total_replays:
        return "matched replays exceed total replays"
    if verdict == Verdict.VERIFIED_REPRODUCTION and (
        v.matched_replays < MIN_VERIFIED_REPLAYS or v.matched_replays != v.total_replays or v.negative_control != "PASS"
    ):
        return "VERIFIED_REPRODUCTION requires >=3/3 matched replays and a passing negative control"
    return None
