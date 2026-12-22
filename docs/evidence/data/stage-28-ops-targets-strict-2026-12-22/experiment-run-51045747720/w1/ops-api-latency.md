# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:31:55.757904+00:00; finished: 2026-12-22T11:32:47.485601+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32768 --token-file /tmp/bco-np7xnw99/token --out build/exp/w1 --label ops-api-latency --profiles saturation`
* **Verdict: BLOCKED** (the acceptance profile (interactive) did not run; capacity profile saturation: p95 447.187 ms at 227.09 req/s (within 500 ms, not part of the verdict))

## Host

| Host fact | Value |
|---|---|
| OS | Linux 7.0.0-1024-azure (build #25-Ubuntu SMP PREEMPT Wed Dec  2 14:21:04 UTC 2026) |
| Platform | Linux-7.0.0-1024-azure-x86_64-with-glibc2.43 (x86_64) |
| CPU | Intel(R) Xeon(R) 6973P-C, 4 logical CPUs |
| Memory | 15.6 GiB |
| Python | 3.12.13 |
| Docker server | 29.4.2 |
| Git commit | `deb59aad3ef168242f3a71f964aee7b2aeb1eb59` |
| BugClone / bench | 0.9.0 / 0.9.0 |

## Method

* Target system: external stack (--api-url).
* Seeded through the REST API: 1 project, 100 cases with one reproduce run each, one service principal per client (50), random slug/idempotency prefix.
* Mix: 7 read endpoints (metadata and queue reads, artifact downloads excluded), rotated per request with seeded ids.
* Profiles: interactive = 2.0 req/s per client; saturation = closed loop, no think time. Each client: 20 warm-up + 200 measured GETs per profile, keep-alive; clients split over 4 load process(es).
* Latency = send to full body read (time.perf_counter); percentiles linearly interpolated; any non-2xx answer or transport error is an error.
* Target (Master §19.7): p95 <= 500 ms overall and per endpoint, no errors, in the acceptance profile (interactive); the capacity profile is compared with the same target and reported beside the verdict.

## Results

Seeded in 7.053 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 447.187 ms, worst endpoint p95 497.378 ms <= 500 ms)

Wall time 44.036 s, throughput 227.09 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 140.073 | 425.747 | 665.95 | 1383.141 | 191.538 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 145.61 | 457.796 | 684.288 | 919.799 | 199.578 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 118.661 | 376.517 | 602.306 | 1416.743 | 164.143 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 137.63 | 430.973 | 684.116 | 1046.812 | 190.321 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 154.86 | 497.378 | 688.091 | 1261.592 | 211.607 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 144.811 | 471.154 | 742.133 | 1414.313 | 201.587 |
| GET /runs/{id} (run status) | 1429 | 0 | 139.964 | 460.483 | 724.369 | 1594.456 | 194.538 |
| **all endpoints** | 10000 | 0 | 139.561 | 447.187 | 693.669 | 1594.456 | 193.332 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
