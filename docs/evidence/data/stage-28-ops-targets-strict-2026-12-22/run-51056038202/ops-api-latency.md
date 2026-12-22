# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T12:24:34.679817+00:00; finished: 2026-12-22T12:27:03.568072+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-xocrq0yq/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 228.945 ms <= 500 ms without errors; informational profile interactive: p95 9.938 ms at 90.89 req/s (within 500 ms, not part of the verdict))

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

Seeded in 7.356 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; informational profile)

Status: **PASS** (overall p95 9.938 ms, worst endpoint p95 11.513 ms <= 500 ms)

Wall time 110.028 s, throughput 90.89 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 5.761 | 9.247 | 13.283 | 117.096 | 6.326 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 6.301 | 10.18 | 13.582 | 133.223 | 6.99 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 4.99 | 8.324 | 10.935 | 70.967 | 5.478 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 6.619 | 10.456 | 14.564 | 88.95 | 7.167 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 7.165 | 11.513 | 15.107 | 116.417 | 7.759 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 5.413 | 8.794 | 11.875 | 101.57 | 5.954 |
| GET /runs/{id} (run status) | 1429 | 0 | 5.854 | 9.647 | 13.262 | 67.17 | 6.472 |
| **all endpoints** | 10000 | 0 | 6.046 | 9.938 | 13.676 | 133.223 | 6.592 |

### Profile: saturation (closed loop; acceptance profile)

Status: **PASS** (overall p95 228.945 ms, worst endpoint p95 249.673 ms <= 500 ms)

Wall time 30.181 s, throughput 331.33 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 124.917 | 220.608 | 294.709 | 344.171 | 135.138 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 129.641 | 249.673 | 302.764 | 386.59 | 141.143 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 113.807 | 189.995 | 281.711 | 337.413 | 123.539 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 126.547 | 246.802 | 298.058 | 360.802 | 138.336 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 127.151 | 233.607 | 293.459 | 392.57 | 136.686 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 119.992 | 211.102 | 297.504 | 361.604 | 129.918 |
| GET /runs/{id} (run status) | 1429 | 0 | 124.58 | 239.759 | 283.352 | 359.077 | 135.515 |
| **all endpoints** | 10000 | 0 | 124.047 | 228.945 | 295.498 | 392.57 | 134.326 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
