---
feature: NNN-short-slug
---

# Tasks: Feature title

> Copy to `specs/NNN-short-slug/tasks.md`. Each task is a level-3 heading `### PREFIX-NN Title`
> followed by exactly these five fields. `PREFIX` is the feature's `task_prefix`; task IDs are
> unique across the repository. `just spec-check` rejects missing fields, unknown requirement IDs,
> unknown dependencies and requirements of the spec that no task covers.

## Tasks

### PREFIX-01 Short imperative title

- **Requirements:** FR-00, T-00
- **Depends on:** none
- **Files:** packages/example/src/..., packages/example/tests/...
- **Verify:** `uv run python -m pytest packages/example -m "not docker"`
- **Status:** planned

### PREFIX-02 Next task

- **Requirements:** FR-00
- **Depends on:** PREFIX-01
- **Files:** ...
- **Verify:** ...
- **Status:** planned

Allowed status values: planned, in_progress, done, blocked. A `blocked` task names the blocker and
the evidence in its body text.
