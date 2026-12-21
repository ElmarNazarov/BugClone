# bugclone-engine (Rust constraint engine)

Deterministic constraint engine behind dataset reduction and synthesis (spec §7, §15.2,
FR-27..FR-34, NFR-11). It is a standalone binary speaking JSONL on stdin/stdout; the Python side
talks to it through `packages/engine-bridge` (`bugclone_engine.EngineClient`).

## Layout

| Crate | Contents |
| --- | --- |
| `crates/protocol` | serde types mirroring `bugclone_domain.models.engine` and `.dataset` field for field (`schema` on the wire, `deny_unknown_fields`, floats rejected in fixtures), `EngineFailure`/error codes, deadlines, canonical JSON + content hash identical to `bugclone_domain.canonical.content_hash`, input checks |
| `crates/constraints` | schema index, iterative Tarjan SCC, load order with cycle classification, fixture loading, row graph, validation (`graph.validate`), closure (`graph.closure`), predicate DSL evaluator, value semantics, random schema/fixture test kit |
| `crates/reducer` | dependency-aware ddmin with a stateless step API (`reduce.next_candidate`) |
| `crates/synthesis` | seeded generation (`candidate.generate`: targeted, mutation, negative control), boundary values, privacy scrubbing, ranking (`candidate.score`) |
| `crates/engine` | `bugclone-engine` binary and request handling (`serve`, `once`, `--version`) |
| `testdata/golden` | JSONL requests/responses and Python-computed hashes shared with the Python tests |
| `bench/nfr11-linux.json` | recorded NFR-11 benchmark report |

Dependencies are pure Rust: serde, serde_json (`raw_value`), sha2, regex / regex-syntax,
rand_chacha, clap, thiserror; proptest for tests. `Cargo.lock` is committed.

## Building

```
cargo build --release --manifest-path packages/engine-rs/Cargo.toml        # native (Linux, Windows gnu/msvc)
cargo test --workspace --manifest-path packages/engine-rs/Cargo.toml
docker build -t bugclone/engine:dev packages/engine-rs                    # container image
python -m bugclone_engine.build                                           # native, falling back to Docker
```

The image is a two-stage build (`rust:1.92-slim-trixie` -> `debian:13.8-slim`, pinned by digest, security updates applied), runs as
UID/GID 65532 and has `bugclone-engine` as entrypoint (`serve` by default). The Python client
runs it with `--network none --read-only --cap-drop ALL --security-opt no-new-privileges:true`.

Cross-compilation for Windows (`x86_64-pc-windows-gnu`, linker `x86_64-w64-mingw32-gcc`) was
verified from Linux. On hosts where Windows Smart App Control blocks freshly compiled unsigned
executables (os error 4551; this also blocks cargo build scripts), build and run the engine in
Docker; the bridge reports the block as `BackendUnavailableError` with that remediation.

## Protocol

```
bugclone-engine serve [--max-input-bytes N] [--time-budget-ms N]    # JSONL loop until EOF
bugclone-engine once  [--max-input-bytes N] [--time-budget-ms N]    # one request from stdin, exit 0 ok / 1 failed
bugclone-engine --version                                            # "bugclone-engine 0.9.0"
```

One request object per line, one response line per request with the same `request_id`:
`{"request_id","ok","result","error","engine_version"}`. `protocol_version` must be
`bugclone.engine.v1` (defaults to it when absent) or the answer is `SCHEMA_MISMATCH`. Operations:
`engine.info`, `graph.validate`, `graph.scc`, `graph.closure`, `reduce.next_candidate`,
`candidate.generate`, `candidate.score`.

Error codes: `INVALID_INPUT` (malformed JSON, wrong field types, unknown operation, floats in
fixtures, roots that match no row, misuse of the reduction protocol), `SCHEMA_MISMATCH`
(inconsistent schema: unknown tables/columns in keys, duplicate names, fixture tables outside the
schema, unknown foreign keys in `include_children_via`, unknown sensitive columns),
`UNSUPPORTED_CONSTRAINT` (predicate outside the evaluable subset), `BUDGET` (line longer than
`--max-input-bytes`, default 128 MiB; wall-clock budget per request, default 110 s; planned
fixture above `max_rows`; evaluation caps) and `ENGINE_ERROR` (internal failure, including a
caught panic). The process never exits on bad input: every request runs on a worker thread with
a 64 MiB stack; a panic becomes `ENGINE_ERROR` and the panic hook prints only the location.
Error messages and details name schema objects (tables, columns, constraints, predicate ids) but
never echo fixture values; serde messages are sanitized (quoted spans redacted except the field
name of missing/unknown/duplicate field errors); an unknown operation name or protocol version is
echoed truncated to 64 characters. Blank lines are ignored; an
over-long line is consumed and answered with `BUDGET` and `request_id: ""`; a line that is not
JSON is answered with `INVALID_INPUT` and the salvaged `request_id` (or `""`).

Inputs are decoded once, straight from the raw JSON text into typed structures, and results are
serialized once without intermediate `Value` trees (results carry whole fixtures).

## Semantics

### Values and canonical hashes

Fixture values are `null`, booleans, signed 64-bit integers and strings; decimals, dates, times,
UUIDs etc. are strings and are compared by their typed meaning (decimal strings numerically,
UUIDs case-insensitively, timestamps as instants). Floats are rejected. Content hashes are
`sha256:` + hex of the canonical JSON (`sort_keys`, `(",", ":")` separators, non-ASCII kept,
Python escaping rules for control characters, U+2028/2029 literal); the golden test proves byte
equality with `bugclone_domain.canonical.content_hash` on unicode, escapes, control characters,
extreme integers and empty tables.

### graph.scc and load order

Foreign keys are edges child -> parent; components come from an iterative Tarjan (no recursion
limit), each sorted by table name and ordered internally by Kahn's algorithm over *hard* edges
(non-deferrable, NOT NULL, not self-referencing); components are listed by their smallest table
name and `order` is a Kahn order of the condensation (ties by smallest table name), so results do
not depend on declaration order. A component is cyclic when it has more than one table or a
self reference; it is `deferrable` when every internal foreign key is deferrable and `loadable`
when its hard edges are acyclic (a nullable or deferrable edge can be loaded in two phases).

### graph.validate

Reports, per row and constraint: unknown tables/columns, primary-key NULL/duplicate, NOT NULL
(an absent cell is fine when the column has a default or is generated), column type/range/length/
precision/enum label/format, unique constraints (NULLs distinct), foreign-key orphans (composite
keys, typed comparison), CHECK constraints expressed in the predicate DSL (fail only on FALSE,
SQL three-valued logic), and `unsupported_cycle` for rows of unloadable cycles, non-NULL
references along back edges of a cycle without deferrable constraints, and row cycles through a
non-deferrable self reference. Returns `load_order`, `deferred_groups` (cyclic loadable
components with deferrable keys) and `unsupported` (opaque CHECKs, schema `unsupported` objects,
unloadable cycles).

### graph.closure

All ancestors of the root rows through every foreign key, plus descendants only through the
foreign keys named in `include_children_via` (name or `table.name`). Rows keep their original
order and content; `rows` lists the keys in table-name order.

### reduce.next_candidate (stateless ddmin)

The caller passes the reference fixture, roots, the opaque `state` from the previous answer and
the oracle verdict (`last_result`) for the pending candidate. Rows reachable upward from the roots
are always kept. Row passes run ddmin over the remaining rows where a *subset* test keeps one
chunk plus its ancestors and a *complement* test removes a chunk plus everything depending on it,
so every candidate is closed under foreign keys. Attribute passes then try to replace non-key
values with the simplest value of the column type (only when strictly smaller canonically).
Passes alternate until neither changes anything: the answer is `one_minimal` (no single
remaining row or attribute can be removed or simplified while the oracle still matches) or
`budget_exhausted` after `max_evaluations`. `infra` verdicts re-propose the same candidate and
count as an evaluation; verdicts are cached by candidate hash; candidates breaking CHECK
constraints are rejected before reaching the oracle. The state is bound to the hashes of schema,
reference fixture, roots and the seed; misuse (missing/extra `last_result`, hash mismatch,
foreign or corrupt state) is `INVALID_INPUT`. `best` always holds the smallest matching fixture so
far with its hash and size; `coverage` counts tested single removals of the current best.

### candidate.generate

Deterministic for the same input and generator version (`bugclone-synth/1`): all randomness comes
from ChaCha8 seeded by SHA-256 of (generator version, seed, label).

* `targeted`: plans row counts from targets, predicate needs and foreign-key closure (`BUDGET`
  when above `max_rows`), builds rows with valid keys and references (self references point to the
  previous row, back edges of cycles stay NULL), then solves goals in order: CHECK constraints,
  `forall` rules, `exists` witnesses (up to 4 rounds; a repair is kept only when it does not
  increase failures). Values come from typed generators, regex samples, `in` lists, ranges,
  boundary values and arithmetic inversion.
* `negative_control`: flips every trigger (`exists` predicates) to "nowhere true" while keeping
  rules and CHECKs; starts from `base_fixture` when given.
* `mutation`: applies mutation `mutation_index` of a seeded, enumerable space over
  `base_fixture` (guided literals, boundary values, duplicate rows, removal of leaf rows); an index
  beyond the space is `BUDGET`.

Privacy: columns marked `sensitive` in the schema or listed in `sensitive_columns`
(`table.column`) never carry base values in the output (keys are remapped consistently, including
referencing columns); `forbidden_values` are scrubbed everywhere. `satisfied`/`unsatisfied` give
the actual truth of each predicate on the output; `violations` is a full validation plus
`unsupported_constraint` entries for populated tables with constraints that could not be verified.

### candidate.score

Ranks by matched, constraints ok, safety ok, then fewer rows, fewer bytes, hash.

## NFR-11 results

`python -m bugclone_engine.bench --sizes 10000,100000,1000000 --repeat 3 --memory` on Linux
(release build, Docker Desktop WSL2, Python 3.12.12). `rust_process_s` is the whole
`bugclone-engine once` process on the pre-encoded request (start, read, parse, graph work,
output); the Python reference works on already-parsed dicts and computes the same answer. Full
report: `bench/nfr11-linux.json`.

| rows | operation | Rust process (s) | Rust via client (s) | Python (s) | speedup | Rust peak RSS |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 10k | graph.validate | 0.012 | 0.012 | 0.033 | 2.78x | 14 MiB |
| 10k | graph.closure | 0.014 | 0.019 | 0.023 | 1.67x | 14 MiB |
| 10k | reduce step | 0.028 | 0.037 | 0.048 | 1.71x | 25 MiB |
| 100k | graph.validate | 0.114 | 0.139 | 0.301 | 2.63x | 103 MiB |
| 100k | graph.closure | 0.109 | 0.137 | 0.250 | 2.28x | 103 MiB |
| 100k | reduce step | 0.247 | 0.424 | 0.695 | 2.81x | 218 MiB |
| 1M | graph.validate | 1.284 | 1.621 | 3.462 | 2.70x | 996 MiB |
| 1M | graph.closure | 1.318 | 1.670 | 2.882 | 2.19x | 995 MiB |
| 1M | reduce step | 3.128 | 5.407 | 7.382 | 2.36x | 2012 MiB |

The 2x target is met for every operation at 100k and 1M rows; at 10k rows process start-up
dominates closure and the reduction step. All results agreed with the reference. The reason for
Rust beyond raw speed: one deterministic implementation of value semantics, hashing and the
predicate DSL shared by validation, reduction and synthesis, with hard input/time budgets and no
interpreter state between requests.

## Testing

* Unit tests in every crate; property tests (proptest): Tarjan equals mutual reachability, load
  order respects every hard foreign key and is independent of declaration order, closure is sound
  and minimal (naive fixed point), ddmin keeps the failure and is 1-minimal for monotone and
  non-monotone oracles, determinism of reduction and generation, budgets, infra retries,
  random schemas generate valid reproducible fixtures.
* `crates/engine/tests/golden.rs`: `testdata/golden/requests.jsonl` must produce exactly
  `responses.jsonl`; every operation and error code is covered; `hashes.json` (computed by Python
  `content_hash`) must equal the Rust hashes; returned candidate hashes are self-consistent.
* Regenerate golden files after an intended behaviour change:
  `uv run python -m bugclone_engine.golden --write --record <path/to/bugclone-engine>`.

## Decisions

* The binary is the only integration surface (JSONL over stdio); there is no Python extension
  module, so the engine can run in a locked-down container and crashes cannot take the worker
  down.
* Every request runs under a deadline (`--time-budget-ms`) checked inside all row loops, plus an
  input size cap; budgets fail with `BUDGET`, never with a partial result.
* Arithmetic accepts decimal strings as numbers (fixtures encode decimals as strings).
* The simplest attribute value is chosen by canonical size, then by kind (`""` beats `null`;
  `false` is not simpler than `true`).
* Unscoped `unique`/`transition` predicates at the top level are evaluated per scope table.
* Row-key maps use a multiply-rotate hasher (FxHash style): inputs are local fixtures under a
  time budget, so SipHash's flooding resistance is not worth 30% of validation time at 1M rows.
* Reduction state format version 2 (stores the best candidate's canonical size); older states are
  rejected with `INVALID_INPUT`.
* Sensitive column names are `table.column` split at the last dot, so schema-qualified tables
  (`public.customers.email`) work.

## Contract gaps

* No per-request budget fields in `EngineRequest`; budgets are command-line flags of the binary.
* No timing/resource diagnostics in `EngineResponse`.
* Seeds are unbounded Python ints in the domain; the engine accepts `i64::MIN..=u64::MAX`.
* Fixture integers are unbounded Python ints in the domain; the engine requires signed 64-bit
  values (`INVALID_INPUT` otherwise; larger numbers belong in `numeric` columns as strings).
* `GraphValidateResult.unsupported` is free text (`"<object>: <reason>"`), not structured.

## Known limitations

* Declared MSRV is 1.80; builds and tests were run with rustc 1.92 only.
* Memory grows with the fixture: about 1 KiB per row for validation/closure and 2 KiB per row
  for a reduction step at 1M rows (owned JSON text, typed rows with per-cell column names,
  indexes, output fixtures). NFR-09's medium size (1M rows) fits a 32 GiB host comfortably.
* Every reduction step re-reads the whole reference fixture and returns the whole best fixture
  (the protocol is stateless); steps on 1M-row fixtures take seconds.
* Unscoped nested `unique`/`transition` predicates and some aggregate inversions are solved
  best-effort by synthesis; what was not achieved is reported in `unsatisfied` and `violations`.
* Synthesized child rows of a sensitive key follow the remapped parent keys; non-key sensitive
  values are regenerated, never copied.
* CHECK constraints are verified only when expressed in the predicate DSL; others are reported as
  unsupported, never as satisfied.
