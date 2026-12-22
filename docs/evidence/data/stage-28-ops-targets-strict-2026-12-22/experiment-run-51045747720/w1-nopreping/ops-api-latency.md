# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:34:27.956123+00:00; finished: 2026-12-22T11:35:19.390993+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32774 --token-file /tmp/bco-q3ppf91m/token --out build/exp/w1-nopreping --label ops-api-latency --profiles saturation`
* **Verdict: BLOCKED** (the acceptance profile (interactive) did not run; capacity profile saturation: p95 439.705 ms at 227.5 req/s (within 500 ms, not part of the verdict))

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

Seeded in 6.824 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 439.705 ms, worst endpoint p95 485.814 ms <= 500 ms)

Wall time 43.956 s, throughput 227.5 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 141.93 | 421.938 | 681.45 | 1222.373 | 192.716 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 154.743 | 456.991 | 667.828 | 1772.872 | 203.695 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 111.918 | 335.76 | 555.681 | 1221.701 | 146.66 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 143.208 | 419.253 | 654.694 | 1005.186 | 190.049 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 156.735 | 485.814 | 778.047 | 1273.517 | 211.126 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 149.56 | 467.907 | 707.576 | 1308.873 | 203.796 |
| GET /runs/{id} (run status) | 1429 | 0 | 142.536 | 463.444 | 766.346 | 1181.495 | 197.732 |
| **all endpoints** | 10000 | 0 | 142.989 | 439.705 | 698.58 | 1772.872 | 192.256 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
