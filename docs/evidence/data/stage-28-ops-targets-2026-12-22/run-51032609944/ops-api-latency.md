# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T10:23:55.971309+00:00; finished: 2026-12-22T10:26:36.222885+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-a4ec2pj6/token --out build/ops-targets --label ops-api-latency`
* **Verdict: PASS** (acceptance profile p95 14.405 ms <= 500 ms without errors; capacity profile saturation: p95 425.421 ms at 238.43 req/s (within 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1021-aws (build #22-Ubuntu SMP PREEMPT Wed Dec  2 13:39:49 UTC 2026) |
| Platform | Linux-7.0.0-1021-aws-x86_64-with-glibc2.43 (x86_64) |
| CPU | Intel(R) Xeon(R) 6975P-C, 4 logical CPUs |
| Memory | 15.3 GiB |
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

Seeded in 6.915 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: interactive (2.0 req/s per client; acceptance profile)

Status: **PASS** (overall p95 14.405 ms, worst endpoint p95 16.194 ms <= 500 ms)

Wall time 110.031 s, throughput 90.88 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 6.669 | 14.411 | 22.989 | 102.504 | 8.343 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 7.202 | 16.194 | 21.057 | 91.0 | 8.704 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 5.747 | 12.384 | 21.192 | 87.842 | 6.955 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 7.632 | 14.937 | 21.65 | 98.236 | 9.022 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 8.196 | 15.752 | 20.08 | 100.285 | 9.433 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 6.319 | 12.474 | 17.796 | 89.029 | 7.446 |
| GET /runs/{id} (run status) | 1429 | 0 | 6.546 | 14.12 | 20.924 | 96.329 | 8.043 |
| **all endpoints** | 10000 | 0 | 7.039 | 14.405 | 21.027 | 102.504 | 8.278 |

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 425.421 ms, worst endpoint p95 462.02 ms <= 500 ms)

Wall time 41.94 s, throughput 238.43 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 130.464 | 412.711 | 634.631 | 883.298 | 182.095 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 136.167 | 462.02 | 712.768 | 1338.852 | 192.891 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 113.131 | 348.659 | 563.767 | 853.389 | 152.967 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 131.784 | 411.932 | 670.85 | 1233.012 | 184.317 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 138.434 | 436.371 | 680.203 | 1048.71 | 194.812 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 140.266 | 454.323 | 695.625 | 1274.056 | 196.353 |
| GET /runs/{id} (run status) | 1429 | 0 | 131.553 | 432.938 | 654.097 | 1204.815 | 185.224 |
| **all endpoints** | 10000 | 0 | 131.343 | 425.421 | 668.884 | 1338.852 | 184.095 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
