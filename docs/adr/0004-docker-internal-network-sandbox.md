# 0004. Docker sandbox on an internal network; Docker socket only in the trusted worker

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (security boundary — changes require a new ADR)
* **Requirements:** FR-11, FR-12, FR-13, FR-16, NFR-06, NFR-23, TH-02, TH-03, TH-04, TH-08, T-05, T-06, T-31

## Context

BugClone builds and runs untrusted repositories. The sandbox is the primary security boundary: no
unapproved egress, no access to host secrets, the Docker daemon or other projects, bounded resources
and guaranteed cleanup.

## Decision

* Each runtime is a Compose project `bc-<runtime8>` on a dedicated network `bc-<runtime8>-net` with
  `internal: true` (default-deny egress) and **no published ports**.
* The policy compiler rejects `privileged`, host network/PID/IPC, Docker socket mounts, host bind
  mounts, `cap_add`, `devices`, unsafe `security_opt` and `sysctls` before anything starts (T-05).
* Executor containers drop all capabilities and set `no-new-privileges`; targets get CPU, memory,
  pids and disk limits (NFR-06) and resource labels for the reaper (`org.bugclone.*`).
* Builds run with `--network none` unless an `ENABLE_DEPENDENCY_EGRESS` approval exists.
* The **hardened profile requires gVisor (`runsc`)**; when it is unavailable the run is denied —
  never a silent fallback to `runc`.
* The **Docker socket is mounted only into the worker** service of the local compose stack (trusted
  local component). The API, web, MCP and every sandbox container never see it. In Kubernetes the
  worker uses a dedicated remote Docker runner host over TLS (`DOCKER_HOST`); a Kubernetes-native
  sandbox executor is not implemented and is reported as unsupported.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Docker-in-Docker privileged sidecar | Privileged containers break the restricted PodSecurity baseline. |
| Firecracker microVMs | Not available on Windows/macOS Docker Desktop; future hardened executor candidate. |
| Kubernetes Jobs as sandboxes | Requires a separate design for per-case network isolation and cleanup; deferred (feature 022). |

## Consequences

* Access to the worker container equals root-equivalent access to the host Docker daemon: the local
  stack binds only to 127.0.0.1 and is documented as **trusted-local** (docs/security-model.md).
* Remote/team deployments must isolate runner hosts from the control plane.

## Verification

Policy compiler unit tests over hostile compose fixtures; Docker-marked tests proving egress denial
with a mock sink (T-06) and malicious build isolation (T-31); contract test
`tests/contract/test_infrastructure.py::test_docker_socket_only_in_worker`.
