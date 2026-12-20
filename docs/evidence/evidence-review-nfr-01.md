# Automated agent review: NFR-01 (recommended and small host profiles)

**Report committed** 2026-12-02

> **Automated agent review, pending maintainer acceptance.** An automated agent compared the
> documentation and the `doctor` checks with the Master text and sampled resource use during the
> recorded benchmark runs; it is not a maintainer review and does not accept NFR-01. Result:
> **partial** — the documentation now states the profiles, but no run on a 4-thread/16 GiB host was
> possible here and `doctor` does not check CPU or memory.

| Field | Value |
|---|---|
| Requirement | NFR-01 (Master §13.1): recommended local host Linux 8 CPU threads, 32 GiB RAM, 100 GB free disk; small profile minimum 4 threads/16 GiB for the demo; do not promise a comfortable parallel full stack on 8 GiB |
| Reviewed tree | `wave3/evidence` (base `main` `c8a9e2f`) |
| Executed by | automated agent (wave-3 evidence task); not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Intel Core Ultra 7 265KF (20 logical CPUs), 64 GiB RAM, 171 GB free on C:; Docker Desktop 29.7.2 with a WSL 2 VM of 20 CPUs and 16 GiB (shared with unrelated containers of other projects during the measurement) |

## Documentation and tooling

| Check | Before this review | After |
|---|---|---|
| `docs/getting-started.md` requirements | "8 GB of memory for Docker is a comfortable minimum", 20 GB disk — contradicts the Master ("do not promise a comfortable parallel full stack on 8 GiB") | states both NFR-01 profiles (8 threads/32 GiB/100 GB recommended; 4 threads/16 GiB small demo profile) and that the parallel full stack is not supported on 8 GiB (commits `ace8026` and `6afbd7e`) |
| `docs/ru/quickstart.md` | "не меньше 8 ГБ памяти" | the same two profiles in Russian |
| `bugclone doctor --json` on this host | checks Python, home, disk (blocked below 5 GiB, warning below 20 GiB), Docker, Compose, images, engine binary, Node.js, packages and ports | unchanged: **no CPU-thread or memory check** against the profiles (proposed to the CLI owner) |

## Measurement during the recorded runs

`docker stats --no-stream` of every BugClone-managed sandbox container (label
`io.bugclone.managed=true`) every 15 s from 00:40 to 01:20 UTC, while the BugCloneBench subset and
the DiscoveryBench subset ran concurrently (two in-process stacks, each with its own worker), plus a
working-set probe of the host processes:

| Quantity | Value |
|---|---|
| Sandbox containers alive at once | up to 10 |
| Sum of sandbox memory per sample | median 155 MiB, max 326 MiB |
| Largest single sandbox container | 60 MiB (each is limited to 1 GiB by the launch policy) |
| Sum of sandbox CPU per sample | median 7 %, max 71 % of one core |
| Host processes per in-process stack | runner with embedded API 85–151 MiB, orchestrator worker 79–137 MiB (working set) |
| Docker VM total (all containers on the host, including unrelated ones) | 5.2 GiB used of 16 GiB at 00:59 UTC |

The demo workloads therefore fit well inside the small profile's memory; the dominant cost is image
builds and dependency installation (CPU-bound, minutes per image the first time), which the samples
above do not include. The browser runner, discovery campaigns with screenshots and the observability
overlay were not part of the sampled workload.

## What is missing for acceptance

1. A demo run (getting started, sections 3–6) on a host or VM limited to 4 threads and 16 GiB, with
   wall-clock times — not possible on this shared host without changing the Docker Desktop VM
   settings.
2. A `doctor` check that reports the host's CPU threads and memory against the two profiles
   (warning below the small profile).
