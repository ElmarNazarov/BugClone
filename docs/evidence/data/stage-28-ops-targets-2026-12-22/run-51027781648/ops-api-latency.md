# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T10:01:16.770230+00:00; finished: 2026-12-22T10:04:32.527506+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-d9mhgjy0/token --out build/ops-targets --label ops-api-latency`
* **Verdict: FAIL** (target missed in profile(s): saturation)

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | AMD EPYC 7763 64-Core Processor, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `0904d6e908f575a8c4aefdf16b899e04d15a59d0` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in every profile.

## Results

Seeded in 7.357 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client)

Status: **PASS** (overall p95 75.318 ms, worst endpoint p95 81.252 ms <= 500 ms)

Wall time 110.204 s, throughput 90.74 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 14.85 | 77.427 | 309.342 | 460.041 | 26.845 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 15.967 | 81.252 | 272.437 | 529.749 | 27.988 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 12.344 | 68.612 | 260.419 | 415.429 | 23.173 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 16.541 | 71.52 | 282.657 | 533.265 | 27.836 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 17.221 | 77.034 | 301.064 | 562.987 | 29.473 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 13.996 | 71.261 | 250.723 | 433.361 | 25.025 |
| GET /runs/{id} (run status) | 1429 | 0 | 14.741 | 69.505 | 302.401 | 471.449 | 26.382 |
| **all endpoints** | 10000 | 0 | 15.269 | 75.318 | 285.042 | 562.987 | 26.675 |

### Profile: saturation (closed loop)

Status: **FAIL** (overall p95 749.692 ms, worst endpoint p95 804.669 ms > 500 ms)

Wall time 75.201 s, throughput 132.98 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 246.208 | 732.028 | 1126.134 | 1837.721 | 328.469 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 255.169 | 734.686 | 1157.188 | 1764.45 | 341.394 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 208.35 | 664.43 | 1012.964 | 2022.77 | 284.389 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 242.931 | 745.964 | 1046.325 | 1884.508 | 329.543 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 272.834 | 804.669 | 1177.959 | 1686.57 | 357.506 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 251.943 | 790.245 | 1098.643 | 2037.828 | 342.526 |
| GET /runs/{id} (run status) | 1429 | 0 | 251.504 | 746.253 | 1182.612 | 1906.989 | 337.226 |
| **all endpoints** | 10000 | 0 | 245.315 | 749.692 | 1144.701 | 2037.828 | 331.582 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
