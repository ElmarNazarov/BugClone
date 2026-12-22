# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T10:36:37.061134+00:00; finished: 2026-12-22T10:39:25.630099+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-n7pds4sr/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 13.895 ms <= 500 ms without errors; capacity profile saturation: p95 500.299 ms at 201.71 req/s (ABOVE 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | AMD EPYC 9V74 80-Core Processor, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `a508234840fb3117d57f965d8d1f09ae268b82d7` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in the acceptance profile (interactive); the capacity profile is compared with the same target and reported beside the verdict.

## Results

Seeded in 7.504 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; acceptance profile)

Status: **PASS** (overall p95 13.895 ms, worst endpoint p95 15.857 ms <= 500 ms)

Wall time 110.037 s, throughput 90.88 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 7.249 | 13.485 | 19.276 | 182.937 | 8.805 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 8.115 | 13.909 | 23.803 | 219.109 | 9.617 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 6.233 | 12.27 | 22.336 | 158.693 | 7.98 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 8.615 | 14.241 | 21.929 | 172.031 | 10.075 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 9.427 | 15.857 | 43.511 | 234.657 | 11.26 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 6.944 | 12.131 | 23.277 | 179.963 | 8.399 |
| GET /runs/{id} (run status) | 1429 | 0 | 7.453 | 13.294 | 26.654 | 192.184 | 9.161 |
| **all endpoints** | 10000 | 0 | 7.779 | 13.895 | 24.372 | 234.657 | 9.328 |

### Profile: saturation (closed loop; capacity profile)

Status: **FAIL** (overall p95 500.299 ms, worst endpoint p95 544.774 ms > 500 ms)

Wall time 49.577 s, throughput 201.71 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 155.765 | 514.764 | 760.721 | 1364.082 | 218.17 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 164.857 | 487.593 | 788.826 | 1313.894 | 224.837 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 131.777 | 432.952 | 645.383 | 940.356 | 181.098 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 153.259 | 497.881 | 757.848 | 1085.146 | 218.582 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 172.343 | 544.774 | 871.41 | 1668.913 | 238.659 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 161.044 | 520.892 | 822.08 | 1170.508 | 225.569 |
| GET /runs/{id} (run status) | 1429 | 0 | 158.507 | 515.33 | 785.877 | 1415.443 | 223.836 |
| **all endpoints** | 10000 | 0 | 156.002 | 500.299 | 791.562 | 1668.913 | 218.681 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
