# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:36:42.489364+00:00; finished: 2026-12-22T11:37:15.538659+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32780 --token-file /tmp/bco-9cv_e8u2/token --out build/exp/w3 --label ops-api-latency --profiles saturation`
* **Verdict: BLOCKED** (the acceptance profile (interactive) did not run; capacity profile saturation: p95 189.168 ms at 330.94 req/s (within 500 ms, not part of the verdict))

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

Seeded in 1.982 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 189.168 ms, worst endpoint p95 202.631 ms <= 500 ms)

Wall time 30.217 s, throughput 330.94 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 98.464 | 183.962 | 265.451 | 431.973 | 107.974 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 104.68 | 202.631 | 302.316 | 427.246 | 114.604 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 89.28 | 169.061 | 241.521 | 364.972 | 97.746 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 99.91 | 195.872 | 283.664 | 416.624 | 111.199 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 102.251 | 200.679 | 317.764 | 445.2 | 111.925 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 94.668 | 192.12 | 270.053 | 472.959 | 105.169 |
| GET /runs/{id} (run status) | 1429 | 0 | 98.729 | 183.751 | 236.859 | 405.738 | 107.584 |
| **all endpoints** | 10000 | 0 | 97.932 | 189.168 | 272.31 | 472.959 | 108.03 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
