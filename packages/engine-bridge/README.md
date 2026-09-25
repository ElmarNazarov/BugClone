# bugclone-engine (Python bridge)

`bugclone_engine` connects the Python platform to the Rust constraint engine
(`packages/engine-rs`, binary `bugclone-engine`) and ships the pure-Python reference used for the
NFR-11 comparison and for property tests.

| Module | Purpose |
| --- | --- |
| `bugclone_engine.client` | `EngineClient` (async JSONL client), `EngineCallError`, `find_engine_binary`, `resolve_engine_command` |
| `bugclone_engine.reference` | pure-Python SCC / structural validation / closure / first reduction step / fixture hash |
| `bugclone_engine.golden` | golden JSONL fixtures shared with the Rust tests (`python -m bugclone_engine.golden --write`) |
| `bugclone_engine.bench` | NFR-11 benchmark (`python -m bugclone_engine.bench`) |
| `bugclone_engine.build` | build helper (`python -m bugclone_engine.build [--mode auto\|native\|docker]`) |

## EngineClient

```python
from bugclone_engine import EngineClient

async with EngineClient() as engine:            # or EngineClient(binary="/path/to/bugclone-engine", timeout_s=120)
    info = await engine.info()
    result = await engine.validate(schema, fixture)  # GraphValidateResult
    scc = await engine.scc(schema)
    closure = await engine.closure(schema, fixture, roots, include_children_via=["items_order_fk"])
    step = await engine.reduce_next(ReduceNextInput(...))
    candidate = await engine.generate(CandidateGenerateInput(...))
    ranking = await engine.score(CandidateScoreInput(...))
    raw = await engine.call("graph.scc", {"schema": {...}})   # untyped escape hatch
```

* One long-lived `bugclone-engine serve` subprocess per client. Calls are serialized with an
  `asyncio.Lock`; every request gets a fresh `request_id` (`bugclone_domain.ids.new_id`) and the
  response must carry the same id (or `""` for envelope errors), otherwise the process is killed
  and `ENGINE_ERROR` is raised.
* `timeout_s` (default 120 s) bounds each call. On timeout the process is killed and
  `EngineCallError(code=BUDGET)` is raised; the next call starts a fresh process. The engine's own
  per-request budget (110 s by default) is below the client timeout, so slow requests normally
  come back as a typed `BUDGET` error first.
* If the process dies (EOF, broken pipe) the client restarts it and retries the request once
  (every engine operation is a pure function of its input). A second failure raises
  `ENGINE_ERROR` with the exit code and a bounded stderr tail (panic locations only: the engine
  never prints payloads).
* Engine errors become `EngineCallError(code, message, details)`; `error_code` /
  `to_bugclone_error()` map them to platform codes: `SCHEMA_MISMATCH -> SCHEMA_MISMATCH`,
  `UNSUPPORTED_CONSTRAINT -> UNSUPPORTED_CONSTRAINT`, `BUDGET -> BUDGET_EXHAUSTED`,
  `INVALID_INPUT -> VALIDATION_FAILED`, `ENGINE_ERROR -> ENGINE_ERROR`.
* `EngineClient.from_command(argv)` runs an explicit command line (wrappers, containers, tests).

### Locating the engine

`resolve_engine_command()` / `find_engine_binary()` use, in order:

1. the explicit `binary` argument;
2. `BUGCLONE_ENGINE_BIN` (a path that does not exist is an error, there is no silent fallback);
3. `BUGCLONE_ENGINE_IMAGE`: run the engine image with
   `docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 64 --memory 4g <image> serve`;
4. `<repo>/packages/engine-rs/target/release/bugclone-engine(.exe)`, then `.../target/debug/...`
   (also under `$CARGO_TARGET_DIR`); the repository is found by walking up from the package and
   from the working directory;
5. `bugclone-engine` on `PATH`.

Nothing found raises `BackendUnavailableError` with remediation `just build-engine`. A binary
that Windows Application Control (Smart App Control) refuses to start (`WinError 4551`) raises
`BackendUnavailableError` that recommends the container mode; BugClone never changes security
settings.

### Building

`python -m bugclone_engine.build` builds natively with `cargo build --release --locked` and probes
the binary; when cargo is missing, the build fails, or the binary cannot be executed it builds the
Docker image `bugclone/engine:dev` instead (`--mode native|docker` forces one path). It prints a
JSON status (`OK`, `FAILED`, `BLOCKED` with remediation) and exits 0/1/2.

## Reference implementation (NFR-11, property tests)

`bugclone_engine.reference` works on the JSON form of the domain models (typed wrappers accept the
Pydantic models). It mirrors the engine's semantics exactly for SCC (component and load order,
cycle classification), structural validation (unknown tables/columns, PK null/duplicate,
NOT NULL with defaults, column types, uniques, FK orphans, cycle loadability), closure (parents
always, children only through `include_children_via`), the first `reduce.next_candidate` answer
(best, candidate, removed rows, hashes) and the canonical fixture hash. CHECK predicates are not
evaluated by the reference; the cross-checks therefore use schemas without CHECKs.

## Benchmark (NFR-11)

```
python -m bugclone_engine.bench --sizes 10000,100000,1000000 --repeat 3 --memory --out bench.json
```

Prints a JSON report per size and operation (`graph.validate`, `graph.closure`, first
`reduce.next_candidate` step) with `rust_process_s` (whole `bugclone-engine once` process on the
pre-encoded request), `rust_roundtrip_s` (EngineClient call), `python_s` (reference on parsed
dicts, same answer), `speedup = python_s / rust_process_s` against the 2x target, agreement of the
results, and with `--memory` the Python peak allocation and the engine's peak RSS (native binary
on Linux). Exit code 2 and `"status": "BLOCKED"` when no engine can be started. Measured results
are recorded in `packages/engine-rs/README.md`.

## Tests

```
uv run python -m pytest packages/engine-bridge
```

* `test_client.py`: transport behaviour against a scripted stand-in process (payload round trip,
  serialization of concurrent calls, crash restart, repeated crash, timeout kill, id mismatch,
  malformed output, error mapping, discovery order, container command, spawn errors).
* `test_reference.py`: the reference against the recorded Rust golden responses (no binary needed).
* `test_golden.py`: golden files in sync with the generator; the live engine reproduces
  `responses.jsonl` byte for byte; the client replays every golden request.
* `test_engine_live.py`: typed operations, a full reduction of one trigger among 1000 rows (T-08),
  reproducible generation (T-09), privacy of sensitive/forbidden values, negative controls,
  scoring, typed failures, restart after the engine is killed.
* `test_crosscheck.py`: hypothesis-generated schemas (composite keys, self and back references,
  deferrable/non-deferrable cycles, uniques) and dirty fixtures; Rust and the reference must agree
  on SCC, structural violations, load order, deferred groups, closure and the first reduction step.
* `test_bench.py`, `test_build.py`: benchmark report shape/agreement and BLOCKED path; build helper.
* `test_container.py` (`docker`, `slow`): builds a `bctest-engine-*` image, runs the client in
  container mode, checks the container runs without network, read-only, as a non-root user and
  is removed after `close()`; the image is deleted afterwards.

Engine-dependent tests skip with the concrete reason when no engine can be started (binary
missing, blocked by Application Control, Docker unavailable). To run them on a host that blocks
unsigned executables, build the image and point the tests at it:
`docker build -t bugclone/engine:dev packages/engine-rs` then `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev`.

## Decisions

* `closure(..., include_children_via: Sequence[str] = ())` instead of a mutable `[]` default
  (ruff B006); any sequence of FK names is accepted.
* `EngineClient.from_command()` (classmethod) and `EngineClient.pid` extend the guide's API
  without changing the documented constructor.
* Requests are encoded once by the client (`json.dumps` of the model dump), responses validated
  with `EngineResponse.model_validate_json`; the stream limit is 512 MiB per response line.
* Crash retry happens at most once per call and only for EOF/broken pipe, never after a timeout
  (a request that timed out would most likely time out again).
* Container mode is opt-in (`BUGCLONE_ENGINE_IMAGE`) and locked down (no network, read-only root,
  no capabilities, no new privileges, pids and memory limits, non-root user in the image).
* The golden generator lives in the package (`bugclone_engine.golden`) because pytest runs with
  `--import-mode=importlib`, which does not allow importing helpers between test modules.
* Hypothesis tests use `database=None` so no example database is written into the repository.

## Contract gaps

* `EngineRequest` has no per-request budget fields; the engine takes `--time-budget-ms` and
  `--max-input-bytes` on its command line and the client only bounds wall time (`timeout_s`).
* `EngineResponse` carries no timing or resource diagnostics, so the benchmark times the process
  from the outside.
* `BUGCLONE_ENGINE_IMAGE` is not listed in the implementation guide's environment variables
  (requested from the integrator).
* `CandidateGenerateInput.seed` / `ReduceNextInput.seed` are unbounded Python ints; the engine
  accepts `i64::MIN..=u64::MAX` and answers `INVALID_INPUT` outside that range.
* `FixtureValue` integers are unbounded Python ints; the engine requires signed 64-bit values and
  answers `INVALID_INPUT` otherwise.

## Known limitations

* The reference does not evaluate CHECK predicates or the predicate DSL; it is a baseline for
  graph work, not a second engine.
* `rust_peak_rss_bytes` is only available for a native engine on Linux (`/proc/<pid>/status`).
* On hosts with Windows Smart App Control, freshly built unsigned engine binaries cannot run;
  use container mode there.
