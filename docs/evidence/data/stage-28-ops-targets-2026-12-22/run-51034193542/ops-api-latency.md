# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T10:36:11.180343+00:00; finished: 2026-12-22T10:39:26.760295+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-0q4kyebx/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 99.362 ms <= 500 ms without errors; capacity profile saturation: p95 749.08 ms at 134.38 req/s (ABOVE 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | AMD EPYC 7763 64-Core Processor, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `ad1cd270b07d215e7ace2352ec0d420be951aa1f` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in the acceptance profile (interactive); the capacity profile is compared with the same target and reported beside the verdict.

## Results

Seeded in 7.594 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; acceptance profile)

Status: **PASS** (overall p95 99.362 ms, worst endpoint p95 115.938 ms <= 500 ms)

Wall time 110.204 s, throughput 90.74 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 14.899 | 108.529 | 278.714 | 405.663 | 29.118 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 16.706 | 113.079 | 253.472 | 383.583 | 30.616 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 13.5 | 74.61 | 212.951 | 330.77 | 23.683 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 16.857 | 115.938 | 273.588 | 336.077 | 30.73 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 18.61 | 96.886 | 263.048 | 438.019 | 31.199 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 13.809 | 87.553 | 259.428 | 399.165 | 26.591 |
| GET /runs/{id} (run status) | 1429 | 0 | 15.724 | 100.639 | 256.454 | 428.989 | 28.703 |
| **all endpoints** | 10000 | 0 | 15.902 | 99.362 | 260.298 | 438.019 | 28.663 |

### Profile: saturation (closed loop; capacity profile)

Status: **FAIL** (overall p95 749.08 ms, worst endpoint p95 817.299 ms > 500 ms)

Wall time 74.414 s, throughput 134.38 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 234.737 | 702.054 | 1053.349 | 1859.869 | 316.967 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 252.56 | 744.39 | 1091.797 | 1799.908 | 339.977 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 204.026 | 670.268 | 1031.381 | 2229.275 | 280.274 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 240.866 | 709.638 | 1211.228 | 2316.034 | 331.149 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 248.415 | 790.011 | 1088.274 | 1744.927 | 343.569 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 239.303 | 812.009 | 1262.664 | 2326.924 | 338.655 |
| GET /runs/{id} (run status) | 1429 | 0 | 239.967 | 817.299 | 1156.923 | 1875.485 | 342.424 |
| **all endpoints** | 10000 | 0 | 236.575 | 749.08 | 1140.499 | 2326.924 | 327.576 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
