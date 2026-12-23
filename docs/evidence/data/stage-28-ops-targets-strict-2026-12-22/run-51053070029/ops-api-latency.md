# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T12:09:16.941135+00:00; finished: 2026-12-22T12:11:51.250380+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-xzplx6c9/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 281.405 ms <= 500 ms without errors; informational profile interactive: p95 12.963 ms at 90.88 req/s (within 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | AMD EPYC 9V45 96-Core Processor, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `da7a003256092e8c105e53735ecc603b1fdedfd9` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in the acceptance profile (saturation); the paced profile is compared with the same target and reported beside the verdict.

## Results

Seeded in 7.4 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; informational profile)

Status: **PASS** (overall p95 12.963 ms, worst endpoint p95 13.727 ms <= 500 ms)

Wall time 110.031 s, throughput 90.88 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 6.866 | 13.137 | 19.701 | 189.432 | 8.081 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 7.555 | 13.727 | 22.21 | 197.95 | 8.686 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 6.113 | 11.025 | 17.197 | 72.444 | 6.816 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 7.978 | 12.923 | 17.953 | 242.45 | 8.936 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 8.403 | 13.495 | 21.836 | 203.395 | 9.498 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 6.696 | 12.468 | 25.872 | 212.613 | 8.026 |
| GET /runs/{id} (run status) | 1429 | 0 | 7.03 | 12.905 | 21.879 | 256.779 | 8.487 |
| **all endpoints** | 10000 | 0 | 7.306 | 12.963 | 21.106 | 256.779 | 8.362 |

### Profile: saturation (closed loop; acceptance profile)

Status: **PASS** (overall p95 281.405 ms, worst endpoint p95 293.929 ms <= 500 ms)

Wall time 35.478 s, throughput 281.86 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 144.156 | 265.896 | 352.34 | 430.507 | 156.904 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 149.796 | 293.929 | 378.85 | 431.172 | 164.783 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 133.364 | 279.111 | 373.18 | 434.701 | 147.667 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 145.179 | 289.55 | 360.926 | 473.161 | 160.558 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 148.703 | 291.786 | 362.516 | 483.311 | 162.63 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 140.191 | 261.028 | 355.751 | 433.961 | 152.386 |
| GET /runs/{id} (run status) | 1429 | 0 | 144.067 | 264.673 | 363.064 | 430.507 | 157.003 |
| **all endpoints** | 10000 | 0 | 143.496 | 281.405 | 369.628 | 483.311 | 157.419 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
