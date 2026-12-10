# bugclone-dependencies

Dependency adapters for BugClone sandboxes (Master spec §§ 12-13, FP-11..FP-15, FT-04, FT-09..FT-11):
HTTP virtualization, a TCP/HTTP fault proxy, Redis / RabbitMQ / Kafka adapters, an event-plan runner
with an asynchronous event oracle (RabbitMQ, Kafka, WebSocket, in-memory), and the flaky lab.

Everything here is meant for **sandbox** dependencies only: unknown HTTP requests are denied, record
mode and the HTTP fault proxy talk only to an explicit egress allowlist, and the broker/store adapters
refuse to touch names or databases outside the namespace they were given.

## Public API

| Module | Entry points |
|---|---|
| `bugclone_dependencies.stubs` | `StubRule` (extends domain `HttpStubRule`), `StubResponse`, `StubSet` (`bugclone.http-stubs.v1`), `StubEngine`, `JournalEntry`, `MismatchEntry`, `NearMiss` |
| `bugclone_dependencies.http_stub` | `StubServer`, `RecordConfig`, `load_stubset`, CLI `python -m bugclone_dependencies.http_stub` (script `bugclone-http-stub`) |
| `bugclone_dependencies.matching` | `PathPattern`, `match_value`, `validate_body_matcher`, `jsonpath_get`, `subset_match` |
| `bugclone_dependencies.templating` | `render`, `validate_template`, `TemplateContext`, `TemplateError` |
| `bugclone_dependencies.clock` | `ClockConfig`, `StubClock` (real / frozen / offset; advanced through the admin API) |
| `bugclone_dependencies.recording` | `Recorder`, `RecordedInteraction`, `RecordReport` |
| `bugclone_dependencies.sanitize` | `sanitize_json`, `sanitize_text`, `sanitize_headers`, `sanitize_query`, `strip_redacted`, `SanitizeReport` |
| `bugclone_dependencies.egress` | `check_upstream(url, allowlist)` |
| `bugclone_dependencies.faults` | `FaultSpec`, `FaultProfile` (`bugclone.fault-profile.v1`), `FaultInjector`, `FaultStats`, `compile_fault_profile(domain FaultProfile) -> FaultProfile` (FP-14) |
| `bugclone_dependencies.sandbox_proxy` | FP-14 sandbox fault proxy, standard library only: `parse_config`, `FaultState`, `SandboxFaultProxy`, `unit_draw`, `control_request`, `main`; CLI `serve --listen --upstream --profile-json [--control]` and `ctl health\|attempt N\|events` (the whole program of `bugclone/fault-proxy`) |
| `bugclone_dependencies.fault_proxy` | `TcpFaultProxy`, `HttpFaultProxy`, `FaultControlServer`, CLI `python -m bugclone_dependencies.fault_proxy` (script `bugclone-fault-proxy`) |
| `bugclone_dependencies.redis_adapter` | `RedisFixture`, `RedisKeySeed`, `RedisAdapter`, `render_commands(_text)`, `parse_commands_text`, `store_plan` |
| `bugclone_dependencies.rabbitmq` | `AmqpTopology`, `AmqpMessage`, `RabbitMqAdapter`, `RabbitMqEventTransport` |
| `bugclone_dependencies.kafka` | `KafkaTopicSpec`, `KafkaRecord`, `KafkaAdapter`, `KafkaEventTransport`, `key_order_violations` |
| `bugclone_dependencies.websocket` | `WebSocketEventTransport` |
| `bugclone_dependencies.events` | `EventPlanRunner`, `EventLog`, `ObservedEvent`, `EventRunRecord`, `EventTransport` (protocol), `InMemoryBus`, `InMemoryTransport` |
| `bugclone_dependencies.event_oracle` | `EventOracleSpec.from_plan`, `evaluate_events`, `EventOracleResult`, `ViolationKey`, `EventViolation` |
| `bugclone_dependencies.flaky` | `FlakyLabConfig`, `plan_attempts`, `run_flaky_experiment`, `wilson_interval`, `default_strict_verdict` |
| `bugclone_dependencies.manifests` | `list_dependency_adapters()`, `require_capabilities()` |

Every adapter with an external backend has `preflight()` returning domain `CapabilityReport`s; an
unreachable backend is reported as `BLOCKED` with remediation text, never as success.

### HTTP virtualizer

* Matching on method, path (`{param}`, `*`, trailing `**`), query, headers and JSON body (JSONPath-subset
  keys such as `$.items[0].sku`, or a subset object). Value operators: `equals`, `not_equals`, `contains`,
  `matches` (anchored, at most 200 chars), `exists`, `absent`, `gt`/`ge`/`lt`/`le`, `one_of`.
* Stateful scenarios (`state_in` / `state_out`, per-scenario state), response sequences
  (`repeat_last` / `cycle`), `times` limits, priorities.
* Templated responses with a closed grammar (`{{ request.body.amount }}`, `{{ state }}`, `{{ seq }}`,
  `{{ now }}`, ...). No expression evaluation.
* Latency (`delay_ms` + seeded `jitter_ms`) and faults: `timeout` (silent hold), `reset` (real TCP RST),
  `rate_limit` (429 + `Retry-After`), `error`.
* Unknown requests: `404` with `{"error": {"code": "STUB_NO_MATCH", ...}}`, journaled as mismatches with
  the three closest rules and the names of the criteria that failed (never values).
* Admin API under `/__bugclone/` (token in `x-bugclone-admin-token`; disabled when no token is set):
  `health`, `journal`, `mismatches`, `state`, `reset`, `PUT rules`, `POST clock`, `recording`.
* Record mode (`--record-upstream URL --egress-allow HOST[:PORT] --record-out FILE`) proxies to an
  allowlisted upstream and exports **sanitized** stub rules (credentials, tokens, e-mails, card numbers,
  connection strings and canaries are redacted at capture time; redacted query values become `exists`
  matchers; binary bodies are kept only as digests).

Image: `adapters/dependencies/images/http-virtualizer/Dockerfile` (python:3.12-slim-bookworm, non-root
uid 10001). Build from the repository root:

```
docker build -f adapters/dependencies/images/http-virtualizer/Dockerfile -t bugclone/http-virtualizer:0.9.0 .
```

The default entrypoint runs the stub server on `0.0.0.0:8080` (rules via `BUGCLONE_STUB_RULES` or
`BUGCLONE_STUB_RULES_FILE`); the fault proxy runs from the same image with
`--entrypoint python ... -m bugclone_dependencies.fault_proxy --mode tcp|http --listen ... --upstream ...`.

### Sandbox fault proxy (FP-14)

`sandbox_proxy.py` is the proxy the runner places in front of one sandbox service
(`DockerRunner.attach_fault_proxy`, see `workers/runner-launcher`). The image
`infrastructure/runner-images/fault-proxy` contains only the interpreter and this file.

* Input: the domain `FaultProfile` (`target_service`, `port`, `protocol` http|tcp, `direction`,
  1-16 scenarios, `seed`, `max_events`), compiled by `compile_fault_profile` into the
  `bugclone.fault-profile.v1` runtime document.
* Scenarios:
  * `delay`: fixed delay plus seeded jitter.
  * `failure`: `reset` (TCP RST), `http_503` or `timeout` (silent hold), with a seeded rate.
  * `retry`: the first N matching requests per (method, path) and attempt fail with the mode.
  * `duplicate`: only for the declared `only_methods`, which default to the idempotent methods.
    The service receives the request twice and the caller sees the first response.
  * `reorder`: matching requests are held in a bounded window (2-16 requests or `hold_ms`) and
    delivered one at a time in a seeded permutation.
  * TCP profiles support `delay` and `reset`/`timeout` failures at connection level, without filters.
* Every decision is a domain `FaultEvent`: sequence, milliseconds since start, scenario and its
  index, action, attempt, method, path without the query string, status, bytes and delay. Headers,
  bodies, query strings and credentials are never recorded. At most `max_events` are kept per
  attempt; the rest are counted (`dropped`, `truncated`).
* Control: a unix socket on the container's private tmpfs, never on the network. `ctl health`
  reports whether the upstream answers, `ctl attempt N` starts attempt N, and `ctl events` returns
  the `FaultEventLog`.

### Event plans and the event oracle

`EventPlanRunner(transport).run(plan)` executes a domain `EventPlan` (`publish`, `expect`, `redeliver`,
`delay`, `drop`, `reorder`, `restart_consumer`) against a transport and returns an `EventRunRecord`
(every publish and delivery with sequence numbers, channel, key, correlation token and message id).
`evaluate_events(plan, record, EventOracleSpec.from_plan(plan, target_violations=[...]))` returns an
`EventOracleResult` with a domain `OracleOutcome`, assertion results and a `FailureSignature`
(`kind="event_order"`). Violations: `missing`, `duplicate` (idempotency, counted by distinct message id),
`late`, `order` (expected partial order), `unexpected`, `payload_mismatch`.

`EventPlan.retry_conditions` tokens understood by the oracle: `allow_duplicates:<step_id>`,
`optional:<step_id>`, `at_most:<step_id>=<n>`. Unknown tokens are rejected.

### Flaky lab

`run_flaky_experiment(experiment_id, case_id, attempt_fn, config, profile_fingerprint)` runs N attempts
with per-attempt seeds, optional jitter and order permutations, bounded concurrency, and returns a
domain `ExperimentResult` (`kind="flaky_repeat"`) with `match_count / sample_count`, the Wilson score
interval and per-attempt `AttemptSummary`s.

## Limitations

* HTTP/1.1 only (no TLS termination, HTTP/2, gRPC or WebSocket stubbing); TLS upstreams are supported in
  record mode and by the HTTP fault proxy.
* The fault proxy has no UDP support and no TLS interception; `error`/`duplicate` faults and
  method/path filters exist only in HTTP mode.
* The sandbox proxy (FP-14) speaks HTTP/1.x. Upgraded connections (WebSocket) are relayed, and only
  inbound faults apply to them. It does not parse HTTP/2, gRPC or TLS: use the `tcp` protocol for
  those, which supports connection-level delay and failure only.
* Event plans: the runner executes `publish`, `redeliver`, `delay` and `expect` over its HTTP
  webhook transport. `drop`, `reorder` and `restart_consumer` run only on the in-process transports
  of this package (in-memory, RabbitMQ, Kafka, WebSocket); the runner reports them as infra errors.
* Broker adapters (FP-12) seed and observe namespace-scoped queues and topics. They promise the
  broker's own delivery semantics (at-least-once with redelivery), never exactly-once for an
  arbitrary application.
* Redis: strings, hashes, lists, sets and sorted sets with TTLs. Streams, modules, Lua and cluster mode
  are not supported.
* Kafka adapter targets a single cluster without SASL/TLS (sandbox brokers); RabbitMQ uses AMQP 0-9-1 via
  aio-pika without TLS.
* The flaky lab never claims `VERIFIED_REPRODUCTION` by itself: without an injected strict verifier
  (fresh sandbox + negative control, owned by the oracle/engine) the best strict verdict is `CANDIDATE`.

## Contract gaps

These local models are not in `bugclone_domain` yet and are candidates for promotion:

* `StubRule` extensions of `HttpStubRule`: `priority`, `scenario`, `query`, `headers`,
  `response_headers`, `response_text`, `responses` + `sequence_mode`, `template`, `jitter_ms`,
  `retry_after_s`, `timeout_hold_ms`; `StubSet` (`bugclone.http-stubs.v1`), `JournalEntry`,
  `MismatchEntry`, `NearMiss`, `ClockConfig`.
* `FaultSpec` / `FaultProfile` (`bugclone.fault-profile.v1`) is the proxy's runtime document. Since
  domain 0.11 the approved declaration is the domain `FaultProfile` with `FaultEvent` /
  `FaultEventLog`. `compile_fault_profile` maps the declaration onto the runtime document. The
  runtime extensions (`phase`, `scenario`, `scenario_index`, `match_path_prefix`) stay local.
* `RedisFixture` / `RedisKeySeed` / `RedisKeyObservation` (`bugclone.redis-fixture.v1`); `StorePlan`
  with `format="redis_commands"` is produced from it. The runner (`load_seed_plan`, FP-13) accepts
  both the command lines (`render_commands_text`) and the fixture document, with the same command
  allowlist as `parse_commands_text`.
* `AmqpTopology`, `AmqpMessage`, `ObservedAmqpMessage`, `KafkaTopicSpec`, `KafkaRecord`,
  `ObservedKafkaRecord`.
* `ObservedEvent`, `EventRunRecord`, `EventExpectation`, `EventOracleSpec`, `EventOracleResult`,
  `ViolationKey`, `EventViolation`; the retry-condition token grammar above.
* `FlakyLabConfig`, `AttemptContext`, `AttemptOutcome` (the result itself is the domain
  `ExperimentResult`).
* Exported stub rules are sanitized by this package's own sanitizer; the integrator should additionally
  run `bugclone_privacy` scanning over recorded stub sets before they are stored as artifacts.

## Decisions

* Unmatched requests return `404` + `STUB_NO_MATCH` (configurable `unmatched_status`) and are never
  forwarded; a stub server is not a proxy outside record mode.
* The admin API requires a token (constant-time comparison); without one it answers `403 ADMIN_DISABLED`
  except for `/__bugclone/health`.
* All randomness (jitter, fault probabilities, attempt seeds, template `uuid`) comes from seeded RNGs so a
  run is reproducible from its profile fingerprint.
* Record mode refuses to start without `--egress-allow`; link-local / metadata addresses are always
  denied, also after DNS resolution.
* Redis reset uses `FLUSHDB` only after verifying a per-runtime sentinel key, and `prepare()` refuses a
  non-empty database or one claimed by another runtime - a misconfigured URL cannot wipe a shared DB.
* Broker adapters are namespace-scoped (`<namespace>` prefix on every exchange / queue / topic).
* Event duplicates are counted by distinct message id: a broker redelivery of the same message is not
  a duplicate, a second *processing* that emits a new message is.
* A publish is logged before it is handed to the transport, so synchronous transports cannot make a
  delivery appear to precede its cause.
* Without declared target violations the event oracle returns `INCONCLUSIVE` (with a reusable
  signature) instead of guessing whether a failure is the reported bug.
* Flaky lab: `INFRA_ERROR`, `TIMEOUT`, `CANCELLED` and `POLICY_DENIED` attempts are excluded from the
  sample; crashes of the attempt function become `INFRA_ERROR`. The default interval is Wilson at 95 %.
* The http-virtualizer image installs from the repository sources (no published wheels yet) and runs as
  uid 10001.
* The sandbox fault proxy is a separate stdlib-only program, not `fault_proxy.py`. Its image then
  needs no installed packages, and the runner can pin and build it locally in seconds.
* Proxy decisions are drawn from `sha256(seed, attempt, scenario index, "<method> <path>", n)`, where n is
  how many requests with the same method and path the scenario saw earlier in the attempt.
  Connection timing and concurrency therefore cannot change which request is faulted.
* A request takes part in at most one reorder window. Requests released from a window are not
  held again by a later reorder scenario.
* TCP decisions are logged when the connection is accepted (the decision point), not when it
  closes.
* `max_events` bounds every attempt separately, so a noisy attempt cannot hide the events of the
  next one.

## Cross-package requests

* `scripts/dev/build_images.py` should also build `bugclone/fault-proxy:dev`
  (`python -m bugclone_runner images build --image fault-proxy`).
* The runner's `host` extra should depend on `bugclone-dependencies` (root `pyproject.toml` /
  `uv.lock`): the runner imports `compile_fault_profile` and `RedisFixture` lazily.

## Tests

```
uv run pytest adapters/dependencies -q            # unit + in-process + docker-marked
uv run pytest adapters/dependencies -q -m "not docker"
```

`tests/test_sandbox_proxy.py` runs the sandbox proxy in process against a local upstream: every
scenario, determinism under the seed, per-attempt bounds, privacy of the event log and the control
socket. The Docker placement of the proxy is tested in `workers/runner-launcher`
(`tests/test_fault_proxy_docker.py`) and end to end in `workers/orchestrator`
(`tests/test_e2e_experiments_docker.py`).

Docker tests use `redis:7.4-alpine`, `rabbitmq:4.0-alpine`, `apache/kafka:3.9.0` (KRaft, single node)
and build the http-virtualizer image; every resource is named `bctest-*`, bound to `127.0.0.1` on
ephemeral ports and removed afterwards. Without a Docker engine these tests skip.
