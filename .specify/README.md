# .specify — Spec-Driven Development workspace

This directory follows the GitHub Spec Kit layout so that Spec Kit-compatible tooling and AI agents
find the project memory and templates where they expect them.

| Path | Purpose |
|---|---|
| `memory/constitution.md` | Project Constitution (Master §20.2), proposed for ratification |
| `memory/agents.md` | Proposed root `AGENTS.md` (SDD-06) |
| `templates/spec-template.md` | Feature specification template (front matter + required sections) |
| `templates/plan-template.md` | Implementation plan template |
| `templates/tasks-template.md` | Task list template (`### PREFIX-NN` blocks with five fields) |
| `templates/adr-template.md` | Architecture decision record template (`docs/adr/`) |

## Command mapping (Master §20.3, §20.6)

| SDD step | How it is done here |
|---|---|
| specify | copy `templates/spec-template.md` to `specs/NNN-slug/spec.md` |
| clarify | answer open questions in the spec's *Clarifications* section; D2/D3 go to `docs/specifications/decisions.md` |
| plan | `specs/NNN-slug/plan.md` from the plan template; ADRs for lasting decisions |
| checklist | the plan's *Checklist* section |
| tasks | `specs/NNN-slug/tasks.md` from the tasks template |
| analyze | `just spec-check` (orphan requirements, unknown IDs, missing mappings) |
| implement | test-first, `@pytest.mark.req(...)` on every behavioural test |
| verify | `just spec-trace`, `just spec-contract-check`, `just spec-release-check` |

The canonical requirement index is `specs/requirements.yaml`; the traceability map is
`specs/traceability.yaml`. See `scripts/spec/README.md` for the guard scripts.
