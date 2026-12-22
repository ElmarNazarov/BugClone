# FP-27: Operational target (Master §19.7): metadata and queue read API p95 <= 500 ms at 50 concurrent clients

* Run label: `ops-api-latency`
* Started: 2026-12-22T11:35:43.893273+00:00; finished: 2026-12-22T11:36:17.832371+00:00
* Executed by: automated agent (bugclone_bench nfr); not a maintainer review
* Command: `python -m bugclone_bench nfr ops-latency --api-url http://127.0.0.1:32777 --token-file /tmp/bco-roiejor2/token --out build/exp/w2 --label ops-api-latency --profiles saturation`
* **Verdict: BLOCKED** (the acceptance profile (interactive) did not run; capacity profile saturation: p95 195.218 ms at 322.66 req/s (within 500 ms, not part of the verdict))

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

Seeded in 2.198 s: {   "cases": 100,   "client_principals": 50,   "projects": 1,   "runs": 100 }

### Profile: saturation (closed loop; capacity profile)

Status: **PASS** (overall p95 195.218 ms, worst endpoint p95 208.295 ms <= 500 ms)

Wall time 30.993 s, throughput 322.66 req/s, error rate 0.0, status codes {'200': 10000}.

| Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| GET /cases/{id} (case metadata) | 1429 | 0 | 122.558 | 197.605 | 273.252 | 319.734 | 131.011 |
| GET /cases/{id}/runs (list) | 1428 | 0 | 128.314 | 208.295 | 293.319 | 429.985 | 137.374 |
| GET /projects/{id} (project metadata) | 1428 | 0 | 110.785 | 179.684 | 265.263 | 315.959 | 118.59 |
| GET /projects/{id}/cases (list) | 1429 | 0 | 123.534 | 204.874 | 278.395 | 345.667 | 132.5 |
| GET /projects/{id}/runs (run list) | 1429 | 0 | 125.448 | 188.608 | 259.786 | 305.754 | 131.857 |
| GET /projects/{id}/runs?status=QUEUED (queue) | 1428 | 0 | 118.3 | 191.444 | 273.59 | 353.591 | 126.683 |
| GET /runs/{id} (run status) | 1429 | 0 | 123.803 | 205.086 | 276.862 | 347.472 | 131.773 |
| **all endpoints** | 10000 | 0 | 122.065 | 195.218 | 274.635 | 429.985 | 129.971 |

## Notes and limitations

* The load generator runs on the same host as the API and the database, so the numbers include contention with the client; a separate client host would only lower them.
* The API's per-principal rate limit (default 20 req/s, burst 120) stays enabled.
* Against the Compose stack the worker keeps claiming the seeded runs while the load runs, so the metadata database also serves the worker's writes.
