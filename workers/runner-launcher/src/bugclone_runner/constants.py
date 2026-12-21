# SPDX-License-Identifier: Apache-2.0
"""Names, labels and defaults shared by the policy compiler, the runners and the sandbox executor."""

from __future__ import annotations

from typing import Final

LABEL_PREFIX: Final = "org.bugclone."
LABEL_RUNTIME_ID: Final = "org.bugclone.runtime_id"
LABEL_RUN_ID: Final = "org.bugclone.run_id"
LABEL_PROJECT_ID: Final = "org.bugclone.project_id"
LABEL_EXPIRES_AT: Final = "org.bugclone.expires_at"
LABEL_MANIFEST_ID: Final = "org.bugclone.manifest_id"
LABEL_PROFILE: Final = "org.bugclone.profile"
LABEL_EXECUTOR_ID: Final = "org.bugclone.executor_id"
LABEL_ROLE: Final = "org.bugclone.role"
LABEL_SERVICE: Final = "org.bugclone.service"
LABEL_LEASE_ID: Final = "org.bugclone.lease_id"
LABEL_TTL_SECONDS: Final = "org.bugclone.ttl_seconds"
LABEL_OCI_RUNTIME: Final = "org.bugclone.oci_runtime"
LABEL_POLICY_VERSION: Final = "org.bugclone.policy_version"
# Cross-tool ownership marker on every Docker resource the launcher creates (``doctor``/cleanup
# tooling filters on it); the ``org.bugclone.*`` labels above stay authoritative for the reaper.
LABEL_MANAGED: Final = "io.bugclone.managed"
LABEL_MANAGED_VALUE: Final = "true"
MANAGED_LABEL_PREFIX: Final = "io.bugclone."
# Label prefixes that user compose files may never set (TH-14 label spoofing).
RESERVED_LABEL_PREFIXES: Final = (LABEL_PREFIX, MANAGED_LABEL_PREFIX)

ROLE_TARGET: Final = "target"
ROLE_EXECUTOR: Final = "executor"
ROLE_PROBE: Final = "probe"
ROLE_BROWSER: Final = "browser"
ROLE_BUILD: Final = "build"
# Labelled marker volume that carries a renewed sandbox expiry (Docker labels are immutable).
ROLE_LEASE: Final = "lease"
# Sandbox fault proxy container (FP-14).
ROLE_FAULT_PROXY: Final = "fault-proxy"

# A renewed lease extends a sandbox by at most runtime.ttl_seconds from now, and never beyond this
# total lifetime since provisioning (the reaper's hard bound for a holder that keeps renewing).
MAX_SANDBOX_LIFETIME_SECONDS: Final = 86_400

ENV_HOME: Final = "BUGCLONE_HOME"
ENV_RUNNER_IMAGE: Final = "BUGCLONE_RUNNER_IMAGE"
ENV_BROWSER_IMAGE: Final = "BUGCLONE_BROWSER_IMAGE"
ENV_FAULT_PROXY_IMAGE: Final = "BUGCLONE_FAULT_PROXY_IMAGE"

DEFAULT_RUNNER_IMAGE: Final = "bugclone/runner:dev"
DEFAULT_BROWSER_IMAGE: Final = "bugclone/browser-runner:dev"
RUNNER_DOCKERFILE: Final = "infrastructure/runner-images/runner/Dockerfile"
DEFAULT_FAULT_PROXY_IMAGE: Final = "bugclone/fault-proxy:dev"
FAULT_PROXY_DOCKERFILE: Final = "infrastructure/runner-images/fault-proxy/Dockerfile"
# Path of the stdlib-only proxy program inside the fault-proxy image.
FAULT_PROXY_PROGRAM: Final = "/opt/bugclone/fault_proxy.py"

HARDENED_OCI_RUNTIME: Final = "runsc"

# Executor container user (matches the runner image Dockerfile).
EXECUTOR_UID: Final = 10001

# In-container exchange paths (guide §6, browser runner I/O contract).
IN_DIR: Final = "/in"
OUT_DIR: Final = "/out"
PLAN_PATH: Final = "/in/plan.json"
CONTEXT_PATH: Final = "/in/context.json"
RECEIPT_PATH: Final = "/out/receipt.json"
UI_PLAN_PATH: Final = "/in/ui-plan.json"
UI_RESULT_PATH: Final = "/out/ui-result.json"
UI_ARTIFACTS_DIR: Final = "/out/artifacts"

# Marker the sandbox executor prints around a receipt written to stdout (``--out -``).
RECEIPT_STDOUT_BEGIN: Final = "-----BEGIN BUGCLONE RECEIPT-----"
RECEIPT_STDOUT_END: Final = "-----END BUGCLONE RECEIPT-----"

# Files never copied into a build context (TH-02, guide §6 "Build contexts exclude .git, .env*, keys").
BUILD_CONTEXT_EXCLUDED_NAMES: Final = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".ssh",
        ".aws",
        ".gnupg",
        ".docker",
        ".kube",
        ".npmrc",
        ".pypirc",
        ".netrc",
        ".git-credentials",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        ".bugclone",
    }
)
BUILD_CONTEXT_EXCLUDED_SUFFIXES: Final = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx")

# Path inside executor containers (a private tmpfs), never a host temp directory.
CONTAINER_TMP = "/tmp"  # noqa: S108
