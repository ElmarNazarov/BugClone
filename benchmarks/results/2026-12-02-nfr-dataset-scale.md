# NFR-09: Dataset scale (small and medium reference profiles) through the Rust engine

**Report committed** 2026-12-02. Dates follow the [report commit](README.md#report-dates). Times and offsets are unchanged.

* Report label: `2026-12-02-nfr-dataset-scale`
* Started: 01:09:58.392712+00:00; finished: 01:10:46.468971+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Reproduction command: `python -m bugclone_bench nfr dataset-scale --engine-image bugclone/engine:dev --out 'C:\bcb\res' --label 2026-12-02-nfr-dataset-scale`
* **Verdict: PASS** (every profile completed with agreeing results and a refused over-limit request)

## Host

| Host fact | Value |
|---|---|
| OS | Windows 11 (build 10.0.26300) |
| Platform | Windows-11 (AMD64) |
| CPU | Intel(R) Core(TM) Ultra 7 265KF, 20 logical CPUs |
| Memory | 63.7 GiB |
| Python | 3.12.9 |
| Docker server | 29.7.2 |
| Git commit | `c67282ee7062cff38ecc0f18248c373cfa2d022a` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Deterministic synthetic FK tree (fan-out 4), integer PKs, one planted orphan row; small = 50,000 rows / 10 tables, medium = 1,000,000 rows / 100 tables (Master NFR-09).
* Engine runner: container (`EngineClient`, one long-lived `bugclone-engine serve`; in container mode the JSON goes through the `docker run -i` pipe, no network, read-only, 4 GiB memory limit).
* Timed per call, end to end (client encode, transfer, engine work, response decode): graph.validate of the whole fixture, graph.closure of 10 deepest rows, the first reduce.next_candidate step for 1 root.
* The pure-Python reference (`bugclone_engine.reference`) recomputes the same answers; results must agree.
* Limit probe: candidate.generate with max_rows = 2,000,000 must be refused with a typed error.

## Results

| Profile | Tables | Rows | Fixture JSON | validate s | closure s (rows) | reduce step s | Python ref s (v/c/r) | Agree | Limit probe | Status |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| small | 10 | 50,000 | 4.1 MiB | 0.304 | 0.361 (30) | 0.555 | 0.252/0.233/0.362 | True | refused INVALID_INPUT | **PASS** |
| medium | 100 | 1,000,000 | 83.4 MiB | 7.103 | 7.415 (50) | 12.371 | 5.431/3.748/7.396 | True | refused INVALID_INPUT | **PASS** |

* small: all operations completed (slowest 0.555 s), results agree, over-limit request refused (fixture built in 0.037 s)
* medium: all operations completed (slowest 12.371 s), results agree, over-limit request refused (fixture built in 0.759 s)

## Notes and limitations

* Timings include the host-to-container pipe; the native engine on Linux is faster (see the NFR-11 report).
* The planted orphan makes graph.validate report exactly one violation; a valid fixture of the same size would cost the same.
