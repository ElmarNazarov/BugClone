# Whole-stack end-to-end tests

Every module below starts its own throw-away compose project (`bctest-<kind>-<random>`) with
ephemeral loopback ports (never 7460-7462), a short temporary `BUGCLONE_HOME` and
`BUGCLONE_WORKER_ID` equal to the project name, and tears it down with `--volumes` in a module
fixture. The teardown asserts that no container, network or volume of the project (by compose
label) and no sandbox labelled with its worker id is left; a failed run still tears down. When the
stack images (`bugclone/{api,worker,web,mcp,runner}:dev`) are missing, the tests are skipped with
"run `just build-images`".

| Module | Marks | What runs |
|---|---|---|
| `test_stack_e2e.py` | `docker`, `e2e`, `slow` | `compose.local.yaml`: front doors, then the four demo apps from report to verified fix |
| `test_observability_e2e.py` | `docker`, `e2e`, `slow` | `compose.local.yaml` + `compose.observability.yaml`: Prometheus, Grafana, OTLP, API scrape |
| `test_team_e2e.py` | `docker`, `e2e`, `slow` (Helm: `docker`, `slow`) | `compose.local.yaml` + `compose.team.yaml` + a test override: Temporal, Caddy TLS, OIDC; Helm offline |
| `test_stack_tooling.py` | none | unit tests of `stack.py`, `run_demo.py`, `small_profile.py`, `install_smoke.py` (no Docker) |

## `test_stack_e2e.py`

1. `docker compose up -d --wait`, then a personal operator token minted inside the API container.
2. Front doors: API `/readyz`; web `/` (redirects to `/login`), then `/login` (HTML with the
   security headers); MCP `/mcp` `initialize` is 401 without a token and returns
   `serverInfo.name == "bugclone"` with one.
3. One test per demo app (`demo-order-system`, `demo-api`, `demo-data-only`, `warehouse-crm`), each
   running `scripts/demo/run_demo.py --case <name>` in-process with `--yes` semantics:
   * the run ends `VERIFIED_REPRODUCTION`, every replay matched (at least three), negative control
     `PASS`;
   * the minimal dataset is smaller than the baseline;
   * the approvals start with `LAUNCH_PLAN` and include `EXPORT_CAPSULE`;
   * the capsule is downloaded and its signature verified with the stack's public key;
   * the offline replay ends `VERIFIED_REPRODUCTION`, matches the capsule and passes the negative
     control;
   * the fix is `VERIFIED_ON_PATCH` on the patched commit.
4. `BUGCLONE_E2E_RECORD` (set by `scripts/dev/stack_evidence.py`) receives the timings and the
   per-case results as JSON.

`warehouse-crm` is expected to fail today and reports `xfail` with the exact reason: its
reproduction ends `CANDIDATE` because the dataset negative control still matches the failure
(`MATCHED_FAILURE`). The trigger predicate (`sum(allocations.quantity) > order_quantity`) cannot see
the stored `allocated_quantity` that the API's confirm check reads, so removing one allocation row
does not remove the defect. The fix belongs to the orchestrator's negative control or to the
predicate language (an aggregate over a filtered set); see "Cross-package requests". If the worker
reports missing actor credentials instead, the test is skipped with that reason
(INTERFACES 6, orchestrator).

## `test_observability_e2e.py`

Every Prometheus target is up and the alert rules are loaded (and `promtool check config` passes
inside the container); Grafana's provisioned datasource is healthy, anonymous access is refused and
both dashboards exist; the collector accepts OTLP/HTTP spans and metrics and deletes sensitive
attributes (`user.email`, an API key, the authorization header) before Prometheus sees them;
Prometheus scrapes the API's `/metrics` with the dedicated scrape token. The last check is skipped
with its reason while the API does not accept that token (wave4/api, INTERFACES 8).

## `test_team_e2e.py`

The test override (written to the temporary home, never to the repository) publishes Caddy, the
Temporal UI and the API on ephemeral loopback ports and adds a pinned Dex
(`ghcr.io/dexidp/dex:v2.46.0`, by digest) with one synthetic static user
(`operator@bugclone.test`) and a random client secret and password. Checked:

* Caddy serves `bugclone.test` with a certificate that verifies against its local CA only (the
  public trust store refuses it), sets HSTS and the security headers, hides `Server`, answers 404 for
  `/readyz` and `/metrics`, and 401 for `/api/v1/me` without a token;
* a Dex ID token (password grant) authenticates `/api/v1/me` through Caddy as `oidc:<sub>`, without
  operator rights; a tampered signature is refused;
* the `bugclone` Temporal namespace exists and the Temporal UI answers; the worker polls that
  namespace and the `demo-data-only` demo runs to `VERIFIED_REPRODUCTION` and `VERIFIED_ON_PATCH`,
  each run as a completed Temporal workflow `bugclone-run-<run id>`. The worker is started after
  the other services and must become healthy within 120 s. Today it exits at start
  (`activity.defn` applied to the bound method `RunActivities.drive`, refused by temporalio 1.38),
  and the test reports `xfail` with exactly that reason; any other worker failure fails the test;
* the Helm chart renders with team values (Temporal, OIDC, ingress with TLS, remote runner) for
  Kubernetes 1.27 and 1.33, and every manifest passes `kubeconform -strict` (pinned image, schemas
  downloaded from the kubernetes-json-schema project; without internet the test is skipped as
  BLOCKED). No cluster is needed.

```sh
just e2e                                  # uv run python -m pytest -q tests/e2e -m e2e
just evidence                             # the demo cases with timings in build/evidence/
uv run python -m pytest -q tests/e2e -m e2e -s   # also print the demo log and the timings
```

## Decisions

1. **One stack per module, one test per demo app.** The stack starts once per module (module
   fixture), and each demo app is its own test, so one failing app does not hide the others. The
   teardown assertion runs in the fixture after the last test.
2. **Scripts are imported from `scripts/`**, not copied. `conftest.py` puts `scripts/dev` and
   `scripts/demo` on `sys.path` for the session and removes the modules afterwards.
3. **Temporary homes are removed with a read-only-aware `rmtree`.** Git writes its objects
   read-only, and Windows refuses to delete them. The fixture asserts that the directory is gone.
4. **`warehouse-crm` is `xfail`, not skipped,** because the stack and the demo work and the verdict
   is the honest product result for that report. The test calls `pytest.xfail` only for that exact
   failure (`negative control did not pass (MATCHED_FAILURE)`); any other failure fails the test, and
   once the negative control is fixed the test passes without a change.
5. **The team test computes Dex's bcrypt hash with the pinned Caddy image** (`caddy hash-password`),
   so the host needs no bcrypt library.
6. **The team test publishes the API directly on a loopback port** for the demo client and the token
   mint. The team topology itself (no published API port) is checked by
   `tests/contract/test_infrastructure.py`; the test only adds what a test client needs.

## Cross-package requests

* **orchestrator (`workers/orchestrator/src/bugclone_orchestrator/temporal/worker.py`):**
  `run_temporal_worker` calls `activity.defn(name=DRIVE_ACTIVITY)(activities.drive)` on a bound
  method; temporalio 1.38 raises `AttributeError: 'method' object has no attribute
  '__temporal_activity_definition'` and the team worker exits at start. Decorate `RunActivities.drive`
  with `@activity.defn(name=DRIVE_ACTIVITY)` in the class (temporalio accepts bound methods of
  decorated methods) or wrap it in a module-level async function.

* **orchestrator / engine:** the dataset negative control for `warehouse-crm` should remove the
  defect, for example by recomputing derived columns (`orders.allocated_quantity`) from the remaining
  rows or by preferring the sequence negative control when the oracle reads stored aggregates.
* **domain (predicate DSL):** an aggregate over a filtered set (`sum(quantity) where status =
  'CONFIRMED'`) would let the demo's trigger name the stored value the API checks.
* **api:** accept `BUGCLONE_METRICS_TOKEN` for `GET /metrics` (INTERFACES 8) and treat an empty value
  as unset.
