# Master `19.8 events demo: the fault injected by the product's FP-14 proxy (2026-12-23)

Automated agent record. It is not a maintainer acceptance: accepting this evidence is a maintainer decision.
Follow-up to [demo-19-8-events-2026-12-23.md](demo-19-8-events-2026-12-23.md), whose limitation 2 ("the fault is
declared by the application, not injected by the product's FP-14 fault proxy") this change removes.

## What changed

* **Product.** An approved oracle may declare ``fault_proxies`` (``OracleSpec``, a list of FP-14 ``FaultProfile``s,
  additive, omitted from the wire while empty). The profiles join the launch manifest of the reproduction, the
  capsule replay, the fix verification and experiments on the case, so the operator's launch approval covers them
  and the runner places the proxies at provision time. Before every evaluation the workflow starts a fresh proxy
  attempt. A backend without fault proxies (the Kubernetes runner, the hardened profile), or a sandbox that misses
  a declared proxy, fails the run as unsupported; the oracle is never evaluated without its fault. A reproduction
  stores each proxy's ``bugclone.fault-events.v1`` log as an artifact, summarizes it in the run report
  (``fault_proxies``: profile fingerprint, decision counts, the proxy attempt of each verification replay and of the
  negative control) and packages it in the capsule as ``evidence/fault-events-<service>.json``. A
  ``fault_injection`` experiment on a service the oracle already faults is blocked.
* **Worker image.** ``bugclone-dependencies`` is now installed in ``bugclone/worker``: the runner launcher compiles
  fault profiles with it. Without it every fault proxy on the local stack ended UNSUPPORTED (first CI run below).
* **Example.** ``examples/demo-events`` has no fault switch any more (``APP_FAULT_INJECTION`` and the ``relay_fault``
  column are gone). A new ``dispatcher`` service consumes the RabbitMQ queue and posts each event to the inventory
  service (``POST /events/{event_id}/apply``); it acknowledges a message after a 2xx answer and returns it to the
  queue otherwise. The approved oracle declares one proxy in front of ``inventory``: direction ``outbound``, seed
  20261223, scenario ``retry`` with ``fail_first_n: 1``, ``http_503``, ``POST``, path prefix ``/events/evt-4071/``. The
  inventory service applies the first delivery of ``evt-4071``, the proxy replaces the answer with HTTP 503, the
  dispatcher returns the message and RabbitMQ delivers the event again. The trigger predicate is now
  ``lost-acknowledgement-trigger`` (``evt-4071`` is pending). The oracle checks, the reference failure, the negative
  control kind (``generated:negative``), the repetitions and the gate are unchanged.
* **Workflow.** ``.github/workflows/demo-events.yml`` additionally runs ``scripts/demo/check_fault_evidence.py`` on the
  signed capsule: the launch template places the oracle's proxy, the capsule carries its fault-event log for the
  same profile fingerprint, the report summarizes it, every verification replay has exactly one injected failure
  below ``/events/evt-4071/`` and the negative control none.

## Verification runs (temporary branch with a push trigger)

The workflow ran from the temporary branch ``tmp/demo-events-fault-proxy-check`` (the feature branch plus a ``push``
trigger for that branch). The branch was deleted afterwards.

| Run | Content | Result |
|---|---|---|
| [51188428203](https://github.com/ElmarNazarov/BugClone/actions/runs/51188428203) | product and example changes, worker image without ``bugclone-dependencies`` | failure: the run ended ``FAILED`` / ``NOT_EVALUATED``, "compiling fault profiles needs bugclone-dependencies on the launcher host" |
| [51189683891, attempt 1](https://github.com/ElmarNazarov/BugClone/actions/runs/51189683891/attempts/1) | plus the worker image fix (commit ``f9191f21``) | success (produce 11 min 45 s, fresh-runner replay 5 min 15 s) |
| [51189683891, attempt 2](https://github.com/ElmarNazarov/BugClone/actions/runs/51189683891/attempts/2) | same commit, re-run | success (produce 12 min 1 s, fresh-runner replay 5 min 29 s) |

Data: [``data/demo-19-8-events-fault-proxy-2026-12-23/``](data/demo-19-8-events-fault-proxy-2026-12-23/) (the capsule
files of attempt 2: minimal and negative-control fixtures, fault-event log, report section).

| | attempt 1 | attempt 2 |
|---|---|---|
| reproduction verdict | ``VERIFIED_REPRODUCTION`` | ``VERIFIED_REPRODUCTION`` |
| matched replays | 3/3 | 3/3 |
| negative control | ``PASS`` | ``PASS`` |
| dataset | 974 -> 18 rows (``budget_exhausted``) | 974 -> 18 rows (``budget_exhausted``) |
| capsule | ``SOURCE_REFERENCE``, signature verified | ``SOURCE_REFERENCE``, signature verified |
| fault evidence (``check_fault_evidence.py``) | ok: 68 proxy decisions (34 ``failed``, 34 ``passed``), injected failures per verification replay [1, 1, 1], per negative control [0] | same |
| offline replay, same host | ``VERIFIED_REPRODUCTION``, matches capsule, negative control ``PASS`` | same |
| fix verification | ``VERIFIED_ON_PATCH`` | ``VERIFIED_ON_PATCH`` |
| offline replay, fresh runner | exit 0, ``VERIFIED_REPRODUCTION``, matches capsule, source verified, negative control ``PASS`` (30.4 s) | same (29.7 s) |
| fixed revision as source | exit 14, ``POLICY_DENIED`` / ``SOURCE_MISMATCH``, 0 repetitions | same |
| reproduce step / whole demo | 296 s / 397 s | 299 s / 401 s |

Profile fingerprint ``sha256:3f1671d4a85ffb4a70b73cbee1409fdbe0e81029eea2d6c43a6e461585905b79`` in both runs. The
reproduction made 104 proxy attempts (100 during dataset reduction, 3 verification replays, 1 negative control);
34 of them ran data in which ``evt-4071`` is pending, and each of those has exactly one ``failed`` (503) and one
``passed`` decision for ``POST /events/evt-4071/apply``. Bugged commit ``e8ea40e5daef5fc6f4219805de93534e2985a4c7``,
fixed commit ``2de26e95e58e2d189d530002e803ecdca0548868`` (the reproducible demo repository of
``setup_demo_repos.py``). Runner image ubuntu24 20261129.29.1, 4 CPUs, Docker 28.0.4.

Observed values (run reports of the product, ``oracle-results.json``), identical in both runs:

| Evaluation | Revision and data | Outcome | duplicate reservations | product 17 reserved / on hand |
|---|---|---|---|---|
| replays 1-3 | bugged, minimal dataset, proxy fault | ``MATCHED_FAILURE`` | 1 | 14 / 10 |
| negative control | bugged, negative-control dataset, same proxy | ``PASS`` | 0 | 4 / 10 |
| baseline re-check of the fix verification | bugged, minimal dataset, proxy fault | ``MATCHED_FAILURE`` | 1 | 14 / 10 |
| fix runs 1-3 | fixed, minimal dataset, proxy fault (the event is still delivered twice) | ``PASS`` | 0 | 9 / 10 |
| negative control on the patch | fixed, negative-control dataset, same proxy | ``PASS`` | 0 | 4 / 10 |

## Limitations (stated as found)

1. **The negative control still drops the targeted event.** The dataset engine's near copy differs from the minimal
   dataset only by outbox row 71 (``evt-4071``); the minimal dataset has no other pending event, so in the negative
   control nothing is delivered and the proxy injects nothing (0 failures, product 17 stays at 4). It shows that the
   failure needs the targeted event under the declared fault; that one delivery is applied once is shown by the fix
   verification (9 reserved, no duplicate, with the fault still injected).
2. **Fault events are recorded for the reproduction only.** The capsule replay and the fix verification place the
   same proxy (the code fails them as unsupported otherwise, and in this application the defect cannot appear
   without the injected answer loss), but their reports do not yet carry their own ``fault_proxies`` section.
3. **Not synthetic-only, reduction stopped at its budget, dependency egress for image builds, ``SOURCE_REFERENCE``
   only**: unchanged from limitations 3-6 of the first record.
4. **Contract version.** ``OracleSpec.fault_proxies`` is an additive change of the proposed v1 baseline
   (``check_contract_freeze.py``: additive only); ``CONTRACTS_VERSION`` was left at 0.13 for the maintainer to decide.
5. **Kubernetes and hardened profiles** do not place fault proxies; a run whose oracle declares them fails there as
   unsupported (unit-tested, not run on a cluster).

## Local checks (Windows 11, Python 3.12)

* Saved results of the new and changed tests: [`data/demo-19-8-events-fault-proxy-results-2026-12-23.json`](data/demo-19-8-events-fault-proxy-results-2026-12-23.json)
  (59 passed); `scripts/spec/analyze.py` derived ASYNC-05 `done` from them (`--update-tasks`).
* `scripts/spec/validate.py`, ``check_contract_drift.py``, ``check_contract_freeze.py`` (0 breaking, 37 additive),
  ``check_traceability.py``: OK (the Master revision is still a draft, as before).
* ``ruff check`` and ``ruff format --check`` on the changed packages, the example and the scripts: clean.
* ``pytest workers/orchestrator/tests workers/runner-launcher/tests -m "not docker"``: 579 passed, 12 skipped (no
  engine binary, no Kubernetes cluster). ``packages/domain/tests`` + ``tests/contract``: 569 passed.
  ``tests/e2e/test_events_example.py``: 10 passed. New tests (written first, failing before the change):
  ``packages/domain/tests/test_oracle_fault_proxies.py``, ``workers/orchestrator/tests/test_fault_proxies_in_runs.py``,
  the fault-attempt test in ``workers/runner-launcher/tests/test_wave4_units.py``, the blocked experiment in
  ``workers/orchestrator/tests/test_experiments.py``, and the example and checker tests in
  ``tests/e2e/test_events_example.py``.
