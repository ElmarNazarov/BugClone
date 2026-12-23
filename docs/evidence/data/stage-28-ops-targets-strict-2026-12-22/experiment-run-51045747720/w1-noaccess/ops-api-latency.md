# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:33:12.022924+00:00; finished: 2026-12-22T11:34:03.656369+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32771 --token-file /tmp/bco-2u9mo28e/token --out build/exp/w1-noaccess --label ops-api-latency --profiles saturation`
* **Verdict: BLOCKED** (the acceptance profile (interactive) did not run; capacity profile saturation: p95 448.716 ms at 228.66 req/s (within 500 ms, not part of the verdict))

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

Seeded in 7.241 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 448.716 ms, worst endpoint p95 491.607 ms <= 500 ms)

Wall time 43.734 s, throughput 228.66 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 139.075 | 430.19 | 726.824 | 1453.142 | 190.944 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 146.665 | 409.658 | 671.962 | 1064.184 | 196.165 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 119.129 | 361.92 | 606.561 | 905.983 | 158.3 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 141.001 | 478.464 | 691.671 | 937.724 | 195.039 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 149.916 | 491.607 | 777.711 | 1283.705 | 208.873 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 143.638 | 464.377 | 710.257 | 1383.601 | 200.958 |
| GET /runs/{id} (run status) | 1429 | 0 | 141.942 | 451.117 | 690.494 | 1140.927 | 194.555 |
| **all endpoints** | 10000 | 0 | 140.13 | 448.716 | 700.782 | 1453.142 | 192.121 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
