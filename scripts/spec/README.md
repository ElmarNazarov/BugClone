# scripts/spec — Spec-Driven Development guard

Pure-Python (stdlib + PyYAML + jsonschema from the dev group), cross-platform tooling that
implements the automation commands of Master spec §20.6. Run them through `uv run python` (the
`just spec-*` recipes do exactly that).

| Command | Script | What it enforces |
|---|---|---|
| `just spec-check` | `validate.py` | SDD artifacts exist; revision manifest digest matches the Master; `specs/requirements.yaml` lists **every** ID of the Master (extracted programmatically, ranges such as `FR-10–17` expanded), IDs unique, English titles, valid scope/verification/status, sections match the Master; `specs/traceability.yaml` maps 100% of IDs to existing feature specs, repository-map code paths and test selectors; feature specs have front matter, required sections, valid IDs, well-formed tasks and no orphan requirements |
| `just spec-trace` | `check_traceability.py` | collects IDs from `@pytest.mark.req(...)` (AST scan of every test file), Rust `// req: ID` comments and `[ID]` in TypeScript test titles; prints coverage per kind; fails on unknown/malformed IDs |
| `just spec-release-check` | `check_traceability.py --release [--scope core\|full]` | fails when an in-scope requirement verified by tests has no test (directly or through its acceptance groups), when a requirement verified by review/benchmark/drill has no recorded evidence, when a requirement is `blocked`/`stale`, or when the Master revision is not approved |
| `just spec-contract-check` | `check_contract_drift.py` | regenerates JSON Schemas from `bugclone_domain` in check mode (`python -m bugclone_domain.schemas --out schemas --check`, equivalent to `bugclone-export-schemas`), reports orphan schema files, validates example documents (`examples/**/oracle.yaml`, sample capsule manifests, discovery specs, invariants, evidence bundles) with the domain model and the exported schema |

All scripts accept `--json` for machine-readable output and `--root` to run against another tree.
Exit status is `0` on success and `1` on any error.

## Data files

* `specs/requirements.yaml` — canonical requirement index (`bugclone.requirements.v1`).
* `specs/traceability.yaml` — requirement → features, code paths, test selectors, acceptance groups.
* `docs/specifications/revision-manifest.json` — Master revision, commit and normalized SHA-256.
* `specs/NNN-slug/{spec,plan,tasks}.md` — feature specifications with YAML front matter.

## Linking tests to requirements

```python
@pytest.mark.req("FR-25", "T-13")
def test_three_fresh_matches_and_control_verify() -> None: ...
```

```rust
// req: FR-28, T-07
#[test]
fn composite_fk_cycle_is_condensed() { ... }
```

```ts
test("[T-26] keyboard user can create and cancel a case", async ({ page }) => { ... });
```

Marker arguments must be string literals so they can be traced statically.

## When the Master changes

`validate.py` fails as soon as the Master digest no longer matches the revision manifest. Re-baseline
by writing a new manifest (revision, commit, digest, approval state), updating
`requirements.yaml` (`master.sha256`, new or changed IDs) and setting affected requirements to
`stale` until their acceptance evidence is re-run (Master §20.5, §20.7).
