# NFR-02: API latency for status/list/read-metadata endpoints

**Report committed** 2026-12-02. Dates follow the [report commit](README.md#report-dates). Times and offsets are unchanged.

* Report label: `2026-12-02-nfr-02-api-latency`
* Started: 01:34:22.225090+00:00; finished: 01:35:57.564888+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Reproduction command: `python -m bugclone_bench nfr api-latency --db both --out 'C:\bcb\res' --label 2026-12-02-nfr-02-api-latency`
* **Verdict: PASS** (every database variant met p95 <= 300 ms without errors)

## Host

| Host fact | Value |
|---|---|
| OS | Windows 11 (build 10.0.26300) |
| Platform | Windows-11 (AMD64) |
| CPU | Intel(R) Core(TM) Ultra 7 265KF, 20 logical CPUs |
| Memory | 63.7 GiB |
| Python | 3.12.9 |
| Docker server | 29.7.2 |
| Git commit | `1a4fd10994e0e74292408b1314f30f516dde7245` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Real API (`python -m bugclone_api serve`, uvicorn) on an ephemeral loopback port, fresh home per variant; PostgreSQL in a throwaway `bctest-pg-*` container (pinned image) or SQLite.
* Seeded through the REST API: 1 project, 100 cases, one queued reproduce run per case (no worker, runs stay QUEUED), one service principal per client.
* 10 concurrent clients, 20 warm-up + 300 measured GETs each, paced at 10.0 req/s per client (keep-alive connections); endpoint mix rotates over the table below with seeded ids.
* Latency = send to full body read (time.perf_counter); percentiles are linearly interpolated; any non-2xx answer is an error.
* Target (Master NFR-02): p95 <= 300 ms overall and per endpoint, no errors.

## Results

### Database: sqlite (SQLite (aiosqlite) file in the BugClone home)

Status: **PASS** (overall p95 193.369 ms, worst endpoint p95 276.605 ms <= 300 ms)

Seeded in 5.812 s: {   "cases": 100,   "client_principals": 10,   "projects": 1,   "runs": 100 }

Wall time 33.44 s, throughput 89.71 req/s, status codes {'200': 3000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 600 | 0 | 44.291 | 100.219 | 139.099 | 332.862 | 50.478 |
| GET /cases/{id}/runs (list) | 600 | 0 | 49.096 | 113.657 | 153.369 | 355.416 | 56.523 |
| GET /projects/{id} (project metadata) | 600 | 0 | 34.425 | 76.521 | 117.721 | 293.004 | 38.913 |
| GET /projects/{id}/cases (list) | 600 | 0 | 144.098 | 276.605 | 350.47 | 450.389 | 146.42 |
| GET /runs/{id} (run status) | 600 | 0 | 46.449 | 106.2 | 161.631 | 346.89 | 53.669 |
| **all endpoints** | 3000 | 0 | 49.192 | 193.369 | 291.859 | 450.389 | 69.201 |

### Database: postgres (postgres (PostgreSQL) 16.16)

Status: **PASS** (overall p95 59.441 ms, worst endpoint p95 73.773 ms <= 300 ms)

Seeded in 5.388 s: {   "cases": 100,   "client_principals": 10,   "projects": 1,   "runs": 100 }

Wall time 33.511 s, throughput 89.52 req/s, status codes {'200': 3000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 600 | 0 | 28.062 | 46.323 | 57.716 | 106.098 | 29.73 |
| GET /cases/{id}/runs (list) | 600 | 0 | 30.893 | 49.209 | 59.766 | 73.995 | 32.516 |
| GET /projects/{id} (project metadata) | 600 | 0 | 26.455 | 42.94 | 51.511 | 71.338 | 27.535 |
| GET /projects/{id}/cases (list) | 600 | 0 | 49.236 | 73.773 | 85.729 | 104.714 | 51.544 |
| GET /runs/{id} (run status) | 600 | 0 | 28.184 | 46.412 | 58.208 | 105.593 | 30.349 |
| **all endpoints** | 3000 | 0 | 31.114 | 59.441 | 75.274 | 106.098 | 34.335 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* Uploads, model calls and builds are excluded by NFR-02 and are not part of the mix.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled; each client is its own principal and stays below it.
* k6/Locust are not used: this asyncio generator is versioned with the product and produces the same concurrent-client profile (D1 tool choice, see benchmarks/runner/README.md Decisions).
