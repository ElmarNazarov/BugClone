# Experiments: flaky repeats, faults, browsers and variants

An experiment re-runs the **verified plan** of a case under controlled variation and reports how the
failure behaves: how often it appears, whether it depends on a fault in a dependency, on the browser
engine, on the event order, on the source revision or on a dependency version. Experiments never
change the verdict of the reproduction they start from. Each arm of an experiment is judged by the
same deterministic verification gate as a reproduction (Master §19.4, FP-07, FP-14, FP-15, BD-13).

## Before you start

* The case needs a run with a reproduced verdict (`VERIFIED_REPRODUCTION` or `SYMPTOM_REPRODUCED`):
  the experiment replays that run's plan, fixtures and oracle.
* Every sandbox an experiment starts goes through the normal launch approval. Variant images,
  fault proxies and extra browser images are part of the launch manifest a human approves.
* An experiment that the worker cannot run on this deployment ends `BLOCKED` with
  `blocked_reasons` and a remediation. It never reports a verdict it did not measure.

## Kinds

| Kind | What varies | Arms |
|---|---|---|
| `flaky_repeat` | Nothing: the same plan `attempts` times with fresh sandboxes and seeds | one |
| `fault_injection` | A declared fault in front of one service (delay, failure, retry, duplicate, reorder) | one, plus the fault event log |
| `cross_browser` | The browser engine: `chromium`, `firefox`, `webkit` | one per browser |
| `event_order` | The order of declared asynchronous events (needs an event plan bound to the case) | one per order |
| `differential` | The source revision: `baseline_ref` against `variant_ref`, same fixtures and profile | baseline and variant |
| `version_variant` | A service image: each `variants` entry `<service>=<pinned image>` replaces one image | baseline plus one per variant |

Pinned revisions are `source:<id>`, `commit:<7-64 hex>` or `snapshot:sha256:<64 hex>`. Variant images
are pinned by digest (`@sha256:...`) or an explicit tag; `latest` is refused. At most 8 variants.

## Running an experiment

CLI:

```sh
bugclone experiment run CASE_ID --kind flaky-repeat --attempts 10 --wait
bugclone experiment run CASE_ID --kind cross-browser --browser chromium --browser firefox --browser webkit --wait
bugclone experiment run CASE_ID --kind fault-injection --fault-profile fault.yaml --wait
bugclone experiment status EXPERIMENT_ID --json
bugclone experiment cancel EXPERIMENT_ID
```

`--wait` exits 0 when the experiment completed, 13 when it failed and 15 when it was cancelled or
timed out. Every command accepts `--json` (stable output on stdout, diagnostics on stderr).

REST (`/api/v1`): `POST /cases/{case_id}/experiments` with an `ExperimentCreate` body answers 202
with an `ExperimentOut`; `GET /experiments/{id}`, `GET /cases/{case_id}/experiments` and
`POST /experiments/{id}/cancel` follow it. The typed fields added in contracts 0.11 (`fault`,
`variants`, `baseline_ref`, `variant_ref`) are available through the REST API and the Python SDK
(`BugCloneClient.create_experiment(case_id, ExperimentCreate(...))`):

```json
{
  "kind": "version_variant",
  "variants": ["api=registry.example.test/demo-api@sha256:4f0c...e1"],
  "baseline_ref": "commit:3b5d2a9",
  "attempts": 3,
  "idempotency_key": "variant-check-1"
}
```

## Fault profiles

A `fault_injection` experiment declares its faults with a typed `FaultProfile` (FP-14):

```yaml
target_service: api          # the sandbox service the proxy is placed in front of
protocol: http               # http | tcp
direction: outbound          # inbound: before the service; outbound: on the response leg
seed: 7
max_events: 1000
scenarios:
  - kind: delay
    delay_ms: 1500
    jitter_ms: 200
    path_prefix: /orders
  - kind: retry
    fail_first_n: 2
    mode: http_503
    methods: [GET]
```

| Scenario | Fields |
|---|---|
| `delay` | `delay_ms` 1-60000, `jitter_ms`, `methods`, `path_prefix` |
| `failure` | `mode` `reset` / `http_503` / `timeout`, `rate` 0-1, `methods`, `path_prefix` |
| `retry` | `fail_first_n` 1-10, `mode`, `methods`, `path_prefix` |
| `duplicate` | `rate` 0-1, `only_methods` (default `GET`, `PUT`, `DELETE`), `path_prefix` |
| `reorder` | `window` 2-16, `hold_ms` 1-10000, `methods`, `path_prefix` |

A `tcp` profile allows only `delay` and `failure` (`reset` / `timeout`) without method or path filters.
Listing `POST` or `PATCH` in a duplicate scenario claims that redelivery is allowed; the approval
reviewer sees that claim. The proxy runs inside the sandbox network only; it never opens egress.

Every proxy decision is logged as a `FaultEvent` (sequence, time, scenario, action, method, path
without query, status, bytes, delay) in a `bugclone.fault-events.v1` artifact
(`ExperimentResult.fault_events_artifact_id`). The log holds no headers, bodies or credentials and
says when it was truncated at `max_events`.

## Reading the result

`ExperimentOut.result` (`ExperimentResult`) reports:

* `strict_verdict` — the verification gate's verdict for the experiment as a whole;
* `match_count` / `sample_count` and a 95% Wilson `confidence_interval` — the statistical view of how
  often the failure signature matched, next to (never instead of) the strict verdict;
* `variants` — one `ExperimentVariantResult` per arm with its own `strict_verdict`, counts, interval,
  negative control (`PASS` / `FAIL` / `NOT_RUN`), `profile_fingerprint` (exact browser or runtime) and
  `blocked_reasons`. Arms are judged separately and never pooled: a bug that only WebKit shows is
  reported as specific to that arm (FP-07);
* `blocked_reasons` — why the experiment, or part of it, could not run.

A flaky failure is reported with its rate and interval; it is never promoted to a verified
reproduction because some attempts matched. When a capsule is built from the case, the experiment
summaries (kind, verdict, counts, interval, fault profile fingerprint, per-arm results, the result
and fault event files) are stored in the capsule manifest (`experiments`), so a replay on another
host can see what was measured.

## Related pages

[Concepts](concepts.md#verdicts) · [Fix proposals and fix verification](fix-proposals.md) ·
[Visual laboratory](visual-lab.md) · [Capsule format](capsule-format.md)
