# SPDX-License-Identifier: Apache-2.0
"""BugClone runner launcher (``workers/runner-launcher``).

Public API (guide §6):

* :func:`validate_compose_policy`, :func:`analyze_compose`, :func:`compile_launch_manifest`,
  :func:`validate_launch_manifest`, :class:`PolicyRule`
* :class:`DockerRunner` - local Docker Compose sandboxes
* :class:`KubernetesRunner` - cluster profile (namespaces, NetworkPolicies, Deployments, Jobs)
* ``python -m bugclone_runner.sandbox_exec`` - executor inside the runner image
* ``python -m bugclone_runner images build`` - build ``bugclone/runner:dev``

Exports are resolved lazily so that the in-sandbox executor imports only what it needs.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "ComposePolicyReport",
    "DockerRunner",
    "KubernetesRunner",
    "PolicyRule",
    "SandboxContext",
    "analyze_compose",
    "compile_launch_manifest",
    "validate_compose_policy",
    "validate_launch_manifest",
]

_EXPORTS = {
    "ComposePolicyReport": "bugclone_runner.policy",
    "PolicyRule": "bugclone_runner.policy",
    "analyze_compose": "bugclone_runner.policy",
    "compile_launch_manifest": "bugclone_runner.policy",
    "validate_compose_policy": "bugclone_runner.policy",
    "validate_launch_manifest": "bugclone_runner.policy",
    "DockerRunner": "bugclone_runner.docker_runner",
    "KubernetesRunner": "bugclone_runner.kubernetes",
    "SandboxContext": "bugclone_runner.context",
}

if TYPE_CHECKING:
    from bugclone_runner.context import SandboxContext
    from bugclone_runner.docker_runner import DockerRunner
    from bugclone_runner.kubernetes import KubernetesRunner
    from bugclone_runner.policy import (
        ComposePolicyReport,
        PolicyRule,
        analyze_compose,
        compile_launch_manifest,
        validate_compose_policy,
        validate_launch_manifest,
    )


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'bugclone_runner' has no attribute {name!r}")
    return getattr(import_module(module), name)
