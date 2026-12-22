# benchmarks/results — recorded benchmark runs

`baseline.json` is the regression baseline (`python -m bugclone_bench baseline`). The dated
`<date>-<suite>.json` / `.md` pairs use the date each report was committed. Ad-hoc runs go to
`runs/` (ignored by git).

## Report dates

The JSON fields `run_label`, `generated_at` (where present), `started_at`, `finished_at` and command
labels use the report's first commit date. This calendar correction preserves the original time of
day, fractional seconds, offset and measurements. It cannot establish the execution day.

Every report names its host, a git commit, the selection and its limitations. Reports of runs
started before commit `b7a6cee` carry the commit checked out when the report was written; the
evidence document lists the commit each run started from. What the numbers mean, what was left out
and why, and which product findings they show are in
[docs/evidence/evidence-benchmarks.md](../../docs/evidence/evidence-benchmarks.md). The reports
are measurements by an automated agent, not maintainer acceptances.

## Reports committed 2026-12-02

| Report | Suite / measurement | Backend | Selection |
|---|---|---|---|
| `2026-12-02-micro` | micro-benchmarks: engine (container mode), oracle, capsule, privacy | none | all four, full mode |
| `2026-12-02-bugclone-bench-inprocess` | BugCloneBench | in-process API + worker, real Docker sandbox | 22 of 86 cases |
| `2026-12-02-discovery-bench-offline` | DiscoveryBench | in-process, real Docker sandbox | 11 scenarios, no build egress (all `ERROR`; kept as the record of the egress gap) |
| `2026-12-02-discovery-bench-primed` | DiscoveryBench with one reproduction primer per app | in-process, real Docker sandbox | 10 scenarios + 2 primer cases; handoff runs not followed (runner defect, fixed afterwards) |
| `2026-12-02-discovery-bench-handoff` | DiscoveryBench, handoff reproduction runs followed | in-process, real Docker sandbox | 4 scenarios |
| `2026-12-02-nfr-02-api-latency` | NFR-02 API latency | real uvicorn API, SQLite and PostgreSQL 16.16 | 10 clients, 100 cases |
| `2026-12-02-nfr-dataset-scale` | NFR-09 dataset scale | engine client, container mode | small and medium profiles |
| `2026-12-02-nfr-11-engine` | NFR-11 engine speedup | Linux container, native binary vs Python | 10k, 100k, 1M rows |

## Wave-4 smoke report committed 2026-12-16

| Report | Suite / measurement | Backend | Selection |
|---|---|---|---|
| `2026-12-16-wave4-smoke` | BugCloneBench 2.0.0 + DiscoveryBench 1.0.0 smoke subset, before the wave-4 branches were merged | in-process API + worker, real Docker sandbox | 4 of 86 cases, 3 of 47 scenarios |

The smoke run checks the wave-4 runner changes (contracts 0.11 fields, paged run events) and the
corrected invoice oracle on a small subset; it is not a suite result. The full locked suites run
after the wave-4 merge. Interpretation: [docs/evidence/wave4-bench-docs-benchmarks.md](../../docs/evidence/wave4-bench-docs-benchmarks.md).

## Reports committed 2026-12-21

| Report | Suite / measurement | Backend | Selection |
|---|---|---|---|
| `2026-12-21-discovery-bench-full` | DiscoveryBench 1.0.0 (and BugCloneBench 2.0.0 in the same merged report), sharded workflow `benchmark-full` run 50886368329 on commit `a482338` (branch `fix/discovery-handoff`) | in-process API + worker per shard, real Docker sandbox, GitHub-hosted Linux runners | all 47 scenarios, all 86 cases |
| `2026-12-21-discovery-bench-invoice-diag` | DiscoveryBench, one API-invariant scenario followed to its verification verdict | in-process, real Docker sandbox, Windows host | `invoice-api-error--functional-fuzz-s1` |

The full report is the workflow's merged artifact, unchanged; its BugCloneBench half is outside the
change it was run for. Interpretation: [docs/evidence/discovery-handoff-2026-12-21.md](../../docs/evidence/discovery-handoff-2026-12-21.md).

## Reports committed 2026-12-22

| Report | Suite / measurement | Backend | Selection |
|---|---|---|---|
| `2026-12-22-discovery-bench-full` | DiscoveryBench 1.0.0 and BugCloneBench 2.0.0 in one merged report, sharded workflow `benchmark-full` run 50903972980 on commit `395d2c6` (temporary branch `verify/discovery-recall`: `fix/discovery-recall` at `9ab9cb3` plus a push trigger) | in-process API + worker per shard, real Docker sandbox, GitHub-hosted Linux runners | all 47 scenarios, all 86 cases |
| `2026-12-22-discovery-bench-invoice-dataset-control` | DiscoveryBench, one API-invariant scenario with the dataset engine, followed to its verification verdict | in-process, real Docker sandbox, Windows host | `invoice-api-error--functional-fuzz-s1` |
| `2026-12-22-bugclone-bench-full` | BugCloneBench 2.0.0 and DiscoveryBench 1.0.0 in one merged report, sharded workflow `benchmark-full` run 50925848670 on commit `6001819` (temporary branch `verify/bench-fp29-2`: `fix/bugclone-bench-fp29` at `117a638` plus a push trigger) | in-process API + worker per shard, real Docker sandbox, GitHub-hosted Linux runners | all 86 cases, all 47 scenarios |

The full reports are the workflow's merged artifacts, unchanged. Interpretation:
[docs/evidence/discovery-recall-2026-12-22.md](../../docs/evidence/discovery-recall-2026-12-22.md) (DiscoveryBench) and
[docs/evidence/fp29-bugclone-bench-2026-12-22.md](../../docs/evidence/fp29-bugclone-bench-2026-12-22.md) (BugCloneBench).
