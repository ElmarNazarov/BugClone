# Automated agent record: NFR-01 host profiles re-measured on main (2026-12-24)

**Report committed** 2026-12-24

> **Automated agent record, pending maintainer acceptance.** The figures come from the artifacts of the
> `host-profiles` workflow run on `main`. Nothing here accepts NFR-01.
> Result: **pass**. All four demo cases verified end to end (reproduction, fix and offline replay) on a
> 4-thread runner with 15.3 GiB, which is below the small profile minimum. Peak use was 0.65 GiB and
> 1.5 threads. The documentation states both profiles, and `bugclone doctor` checks them.

| Field | Value |
|---|---|
| Requirement | NFR-01 (internal specification §13.1): recommended local host Linux 8 CPU threads, 32 GiB RAM, 100 GB free disk; small profile minimum 4 threads/16 GiB for the demo; do not promise a comfortable parallel full stack on 8 GiB |
| Earlier records | [evidence-review-nfr-01.md](evidence-review-nfr-01.md) (2026-12-02, partial: no 4-thread run, `doctor` had no CPU/memory check), [nfr-01-19-host-profiles-2026-12-21.md](nfr-01-19-host-profiles-2026-12-21.md) (2026-12-21, partial: 15.6 GiB below the literal 16 GiB, `warehouse-crm` ended `CANDIDATE`) |
| Workflow run | `host-profiles` [51582288703](https://github.com/ElmarNazarov/BugClone/actions/runs/51582288703), job "NFR-01 small profile" 159427073218, 2026-12-24 12:12–12:23Z, conclusion success |
| Tree | `main` at `b2c92213` (the run records it as `ea871a15`; commit IDs follow the public history rewritten on 2026-12-24 (internal specification removed); the workflow runs record the pre-rewrite IDs). `main` is now `d7adf302`: PR #71 (maintainer decisions) and PR #73 (internal specification moved out of the public repository) sit between the two and change no product code |
| Runner | GitHub-hosted `ubuntu-latest`: Ubuntu 26.04.1, Intel Xeon 6975P-C, 4 vCPU, Docker Engine 29.4.2, Compose 5.1.3; Docker engine memory 16 463 368 192 bytes (15.3 GiB) |
| Executed by | automated agent; not a maintainer review |
| Raw data | [data/evidence-refresh-2026-12-24/host-profiles-51582288703/](data/evidence-refresh-2026-12-24/host-profiles-51582288703/): `small-profile.json`, `doctor.json`, `host-facts.txt` |

## Small profile run

`scripts/dev/small_profile.py` started the stack on `compose.small.yaml`: api, worker, web, mcp and
PostgreSQL, worker concurrency 1, sandboxes pinned to cpuset 0-3, memory budget 16 GiB.
`docker compose up --wait` took 22.8 s, including the web container's healthcheck. Each case then ran
through the public API: file the report, reproduce, export and verify the capsule, replay it offline,
verify the fix.

| Case | Reproduction | Offline replay | Fix | Wall time |
|---|---|---|---|---:|
| `demo-order-system` (UI + API + PostgreSQL) | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | VERIFIED_ON_PATCH | 82.5 s |
| `demo-api` (API only) | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | VERIFIED_ON_PATCH | 73.3 s |
| `demo-data-only` (data only) | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | VERIFIED_ON_PATCH | 117.0 s |
| `warehouse-crm` | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | VERIFIED_ON_PATCH | 108.8 s |

`warehouse-crm`, which ended `CANDIDATE` on 2026-12-21, now verifies as well.

| Resource (94 samples, every 2 s) | Value | Small profile |
|---|---:|---:|
| Peak memory of the stack and sandboxes | 0.646 GiB | 16 GiB |
| Mean memory | 0.413 GiB | |
| Peak CPU | 1.487 threads | 4 threads |
| Mean CPU | 0.309 threads | |
| Peak containers at once | 8 | |
| Sandbox containers pinned to the small cpuset | 52 (1 pin attempt failed because the container had already exited) | |
| Within the 16 GiB budget | true | |
| Leftover containers, networks, volumes | none | |

## `bugclone doctor --json` on the runner (exit 0)

| Check | Level | Detail |
|---|---|---|
| `cpu`, `docker-cpu` | supported | 4 CPU threads: meets the small profile, below the reference profile |
| `memory`, `docker-memory` | experimental | 15.3 GiB: below the small profile (demo minimum): 4 CPU threads, 16 GiB RAM |
| `disk` | supported | 88.3 GiB free; below the NFR-01 reference profile (100 GB free disk) |

## Documentation (review)

[Getting started §1](../getting-started.md#host-profile-nfr-01) states the recommended profile
(8 threads, 32 GiB, 100 GB) and the small demo profile (4 threads, 16 GiB). It also says that the full
stack with parallel runs is not supported on an 8 GiB machine, and that `doctor` compares the host and
the Docker engine with both profiles. The `doctor` output above shows that comparison.
[docs/ru/quickstart.md](../ru/quickstart.md) gives the same two profiles in Russian.

## Result against the internal specification threshold

* **Small profile, minimum 4 threads/16 GiB for the demo: met.** The demos ran on 4 threads and
  15.3 GiB, so on less memory than the minimum, and used at most 0.65 GiB and 1.5 threads. Any host
  that meets the minimum therefore has more than this run needed. The 2026-12-21 record called the
  result partial because the runner's 15.6 GiB is below the literal 16 GiB. That shortfall is in the
  runner, not in the product: the requirement sets a minimum for the host, and the demo works below it.
* **Recommended profile 8 threads/32 GiB/100 GB: met as a stated recommendation (review).** The internal specification
  verification for NFR-01 is review plus measurement. The measurement is the small profile; the
  recommended profile is a documented recommendation, and `doctor` checks it.
* **No promise of a comfortable parallel full stack on 8 GiB: met** (documentation above).

**NFR-01: pass** (automated agent result; acceptance is the maintainer's step).

## Limits

* No run on an 8-thread/32 GiB Linux host. No such hosted runner is available on this account.
* One run of `main` on one day. A second run on the branch of this record (web image fix only)
  [51585484814](https://github.com/ElmarNazarov/BugClone/actions/runs/51585484814) gave the same verdicts for all four cases (peak 0.65 GiB). The 2026-12-21 runs ([50780581088](https://github.com/ElmarNazarov/BugClone/actions/runs/50780581088), [50784451596](https://github.com/ElmarNazarov/BugClone/actions/runs/50784451596)) gave the same
  verdicts for the three internal specification §17 profiles.
* `doctor` reports a 15.3 GiB host as `experimental` (below 16 GiB). It compares with the literal
  specification figure, and the agent did not change that threshold.
