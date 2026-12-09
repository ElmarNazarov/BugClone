# bugclone/fault-proxy image (FP-14)

Sandbox fault proxy used by `DockerRunner.attach_fault_proxy` (`workers/runner-launcher`) and by the
`fault_injection` experiment. The image is the pinned `python:3.12.12-slim-bookworm` interpreter
plus one stdlib-only program, `adapters/dependencies/src/bugclone_dependencies/sandbox_proxy.py`,
copied read-only to `/opt/bugclone/fault_proxy.py`. Nothing is installed with pip.

## Build

The build context is the repository root; `Dockerfile.dockerignore` admits only the proxy program.

```text
python -m bugclone_runner images build --image fault-proxy          # tag bugclone/fault-proxy:dev
docker build -f infrastructure/runner-images/fault-proxy/Dockerfile -t bugclone/fault-proxy:dev .
```

`BUGCLONE_FAULT_PROXY_IMAGE` overrides the tag the runner uses. `DockerRunner.preflight()` reports the
image as the `fault-proxy-image` component (`BLOCKED` with the build command when it is missing), and
`attach_fault_proxy` raises `UnsupportedError` with the same remediation instead of starting anything.

## Program

```text
fault_proxy.py serve --listen 0.0.0.0:<port> --upstream <host>:<port> --profile-json <bugclone.fault-profile.v1 JSON> [--control PATH]
fault_proxy.py ctl health | attempt <n> | events [--control PATH]
```

* `serve` validates the profile (a document compiled by `bugclone_dependencies.faults.compile_fault_profile`
  from the domain `FaultProfile`), listens on the service port and forwards to the upstream.
* The control channel is a Unix socket (`/tmp/bugclone-fault-proxy.sock`, mode `0600`) on the
  container's private tmpfs. It is reachable only through `docker exec` by the trusted launcher, never
  over the network. `ctl events` prints a `bugclone.fault-events.v1` log.

## Runtime hardening (set by the runner)

| Control | Value |
|---|---|
| User | `10001:10001` (image default and `--user`) |
| Root filesystem | `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=8m` |
| Capabilities | `--cap-drop ALL`, `--security-opt no-new-privileges:true`, gVisor `runsc` on the hardened profile |
| Resources | `--memory 128m --cpus 0.5 --pids-limit 64` |
| Network | only the sandbox's internal network (no published ports, no egress) |
| Labels | the sandbox ownership labels plus `org.bugclone.role=fault-proxy` and `org.bugclone.service=<target>`; `cleanup` and the reaper remove it with the sandbox |

## Decisions

* The proxy program has no dependencies outside the standard library, so the image is the pinned
  base interpreter plus one read-only file. It builds in seconds from the local sources, and no
  package index is contacted during the build.
* The build parses the program and runs `--help` as uid 10001. A broken program fails the image
  build instead of the first experiment.
* The runner, not the image, applies the hardening flags, the same way as for every other
  sandbox executor. The image only fixes the user and the entrypoint.
