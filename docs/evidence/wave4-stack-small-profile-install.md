# Wave 4 stack evidence: the small host profile (NFR-01) and the install test (T-30)

**Who and where.** An automated agent (the Claude Code wave-4 "stack builder", branch
`wave4/stack`, git worktree) ran both measurements on the maintainer's workstation:
Windows 11 Pro 10.0.26300 (AMD64, 20 logical CPUs, 64 GiB RAM), Docker Desktop server 29.7.2 with
Compose 5.4.0 (Docker VM: 20 CPUs, 15.62 GiB), git 2.55.0.windows.3, uv 0.11.32, just 1.59.0,
Python 3.12.9. Unrelated containers of other projects were running on the same daemon. This file
restates the reports the two scripts wrote; nothing was filled in by hand. It is an automated
agent's record, not a maintainer review or approval. All data is synthetic.

## 1. NFR-01: the demo on an emulated small host (4 threads, 16 GiB)

Command (run from the worktree at `4260f6d` with `scripts/dev/small_profile.py` not yet committed;
the same file was committed unchanged as `34d3c4b`):

```sh
uv run python scripts/dev/small_profile.py --case demo-order-system --case demo-data-only --out small.json
```

What it emulates: `compose.small.yaml` pins every stack service to CPU threads `0-3` of the Docker
VM and limits memory (metadata-db 1 GiB, migrate 512 MiB, api 1 GiB, worker 2 GiB, web 512 MiB,
mcp 256 MiB; 5.25 GiB in total) with one job at a time. Every sandbox container the worker creates
is pinned to the same four threads with `docker update --cpuset-cpus 0-3` as soon as the sampler
sees it (46 pinned; 6 had already exited). `docker stats --no-stream` of the stack and its sandboxes
was sampled every 2 s (151 samples in 712 s). Not emulated: image builds run in the Docker daemon's
BuildKit and use every VM thread; the VM itself has 15.62 GiB, so the 16 GiB budget is checked
against measured container memory, not enforced as a host limit.

Window 10:35:38 – 10:48:05 UTC, project `bctest-small-d44dde38`, exit code 0.

| Item | Value |
|---|---|
| `docker compose up --wait` with the small overlay | 26.17 s |
| `demo-order-system` | **VERIFIED_REPRODUCTION**, offline replay VERIFIED_REPRODUCTION, fix **VERIFIED_ON_PATCH**; 125.5 s (reproduce 39.53, offline replay 27.61, verify fix 48.55) |
| `demo-data-only` | **VERIFIED_REPRODUCTION**, offline replay VERIFIED_REPRODUCTION, fix **VERIFIED_ON_PATCH**; 586.1 s (reproduce 427.88, offline replay 47.27, verify fix 100.52) |
| Containers at once (stack + sandboxes), peak | 8 |
| Memory of stack + sandboxes (sum of `docker stats` usage) | peak 0.688 GiB (738,826,647 bytes), mean 0.52 GiB |
| CPU of stack + sandboxes (sum of `docker stats` CPU %, in threads) | peak 1.641 threads, mean 0.501 threads |
| Within the 16 GiB budget | yes |
| Leftovers after `down --volumes` | none (containers, networks, volumes) |

For comparison, the same demos without the small overlay on this host: `demo-order-system` 188.7 s
and `demo-data-only` 483.9 s in
[wave4-stack-demos-observability-backup.md](wave4-stack-demos-observability-backup.md) (different
runs, other workloads on the daemon at the same time, so the difference is not a profile effect).

Assessment by the agent (not an acceptance of NFR-01): the demo completes on four pinned threads
with the whole BugClone workload far below 16 GiB. A run on real 4-thread/16 GiB hardware, image
builds included, has not been made.

## 2. T-30: install from a clean checkout following `docs/getting-started.md`

Command:

```sh
uv run python scripts/dev/install_smoke.py --workdir C:\bcx --image-tag t30-32829c74 \
  --app-control-workaround --out smoke.json
```

The script cloned commit `82b3977` into `C:\bcx\bci-rplokp7c\bugclone`, read the marked blocks of
that clone's `docs/getting-started.md` and ran them as written in the clone, with
`BUGCLONE_HOME` in the work directory, compose project and worker id `bctest-install-f768c33d` and
ephemeral loopback ports. Window 10:50:19 – 10:55:33 UTC (5 min 14 s). Result: **PASS**.

| Step | Command (from the guide) | Exit | Time |
|---|---|---|---|
| clone | `git clone` + `checkout 82b3977` | 0 | 1.2 s |
| install | `uv sync --all-packages` | 0 | 12.7 s |
| install | `just build-images` (see deviation 2) | 0 | 80.9 s |
| up | `just up` | 0 | 27.4 s |
| demo | `just demo --yes` | 0 | 179.5 s |
| down | `just down --volumes` | 0 | 4.9 s |

`just demo --yes` exits 0 only after `VERIFIED_REPRODUCTION`, a capsule whose signature verified
against the stack's key, an offline replay that matches the capsule and `VERIFIED_ON_PATCH`
(`scripts/demo/run_demo.py` raises a typed error for every other outcome). That run's version of the
script did not keep the demo's printed summary; the script now stores the last 40 lines of the demo
step in the report (`b49a452`). No container, network or volume of the project or its worker was
left; the work directory and the `t30-32829c74` image tags were removed afterwards. One file-system
leftover outside the work directory was found: `just demo` keeps its working directory with the
exported capsule in the user's temporary directory (`%TEMP%\bcdemo-snkfw4_3`, about 0.6 MB) so the
reader can open the capsule. The agent deleted it, and the smoke test now points `TMP`, `TEMP` and
`TMPDIR` into its own work directory (`3ad9bbb`).

Deviations, listed by the script in its report:

1. Windows Application Control blocked the virtual environment's `python.exe` launcher that
   `uv sync` created; `--app-control-workaround` replaced it with the signed base
   interpreter of `uv python find --system 3.12`. A host without this policy needs no workaround;
   [Troubleshooting](../troubleshooting.md#windows-application-control) describes the policy.
2. `just build-images` ran as `uv run python scripts/dev/build_images.py --tag t30-32829c74`, and the
   stack used those tags, so the shared `bugclone/*:dev` tags that other work on this host uses were
   not overwritten. The build is the same script and Dockerfiles; only the tag differs. The layer
   cache from the earlier `:dev` build was warm, so 80.9 s is not a cold build time.
