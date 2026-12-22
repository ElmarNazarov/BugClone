# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:54:34.838890+00:00; finished: 2026-12-22T11:57:07.928692+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-cq_ynhi8/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 284.011 ms <= 500 ms without errors; informational profile interactive: p95 24.307 ms at 90.88 req/s (within 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | AMD EPYC 9V45 96-Core Processor, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `9384d42edac69cd3cba919dad77c54c99ca48e96` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in the acceptance profile (saturation); the paced profile is compared with the same target and reported beside the verdict.

## Results

Seeded in 7.073 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; informational profile)

Status: **PASS** (overall p95 24.307 ms, worst endpoint p95 26.538 ms <= 500 ms)

Wall time 110.037 s, throughput 90.88 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 9.491 | 24.049 | 49.788 | 210.186 | 12.045 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 10.337 | 24.495 | 55.201 | 194.738 | 12.851 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 8.565 | 22.942 | 52.596 | 202.283 | 11.054 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 10.677 | 24.717 | 51.109 | 215.608 | 12.99 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 11.276 | 26.538 | 49.957 | 212.316 | 13.717 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 9.231 | 22.088 | 46.193 | 175.245 | 11.156 |
| GET /runs/{id} (run status) | 1429 | 0 | 9.7 | 23.278 | 44.038 | 198.761 | 11.804 |
| **all endpoints** | 10000 | 0 | 9.928 | 24.307 | 49.527 | 215.608 | 12.231 |

### Profile: saturation (closed loop; acceptance profile)

Status: **PASS** (overall p95 284.011 ms, worst endpoint p95 294.286 ms <= 500 ms)

Wall time 34.657 s, throughput 288.54 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 140.632 | 286.115 | 340.058 | 473.368 | 155.075 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 146.253 | 294.286 | 346.922 | 457.353 | 160.632 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 128.857 | 260.216 | 321.338 | 422.215 | 141.187 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 142.169 | 292.224 | 357.61 | 497.808 | 157.099 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 143.664 | 288.792 | 371.927 | 458.829 | 158.025 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 135.112 | 274.18 | 340.179 | 445.204 | 148.515 |
| GET /runs/{id} (run status) | 1429 | 0 | 140.69 | 282.777 | 343.831 | 423.178 | 153.935 |
| **all endpoints** | 10000 | 0 | 139.876 | 284.011 | 349.313 | 497.808 | 153.496 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
