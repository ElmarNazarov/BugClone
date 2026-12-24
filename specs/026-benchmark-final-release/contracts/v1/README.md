# Public contract baseline v1

Status: **baseline, not yet frozen**. This directory is the v1 baseline of BugClone's public contracts
and the tool that keeps them backward compatible. It becomes the frozen v1 surface in the release
commit of 1.0.0 (Master stage 29: "Freeze API/schema v1"), which exists only after the maintainer's
final approval of stage 29. Nothing here records that approval.

## What is already fixed by the Master and the specs

These rules are not new; the baseline only makes them checkable:

* NFR-21: public schemas stay backward compatible within a major version.
* §19.10: patch releases 1.0.x carry fixes and security patches; minor releases 1.x add backward
  compatible capabilities; a major 2.x needs an RFC, a migration guide and a deprecation policy.
* §10.1: REST base path `/api/v1` with a stable error envelope; §10.2: CLI exit codes 0, 10–15 and
  stable `--json` output; §10.4: a stable MCP tool contract; §11: capsule manifest
  `bugclone.capsule.v1`; §6 and §20.4: versioned JSON schemas (`bugclone.*.v1`).

The identifiers in [versions.json](versions.json) are the ones the code already publishes; no version
was changed for this baseline.

## Snapshot

| File | Surface | Generated from |
|---|---|---|
| [json-schemas.json](json-schemas.json) | every file under `schemas/` (capsule manifest and portability included) | the published schema files |
| [openapi.json](openapi.json) | REST paths, methods, parameters, request bodies, response codes, component schemas | `bugclone_api.app.create_app().openapi()` |
| [cli.json](cli.json) | `bugclone` commands, options, arguments, choices, exit codes | the Typer/Click command tree, `ExitCode` |
| [mcp.json](mcp.json) | MCP tools (input and output schemas, read-only flag), resource templates, prompts | `bugclone_mcp.tools.TOOLS` |
| [versions.json](versions.json) | protocol and schema identifiers, REST base paths | `bugclone_domain.version` |

Each surface keeps only what a client depends on: names, type signatures, required fields, closed
objects and enum values. Descriptions and examples are left out, so wording changes never fail the
check.

## The check

```sh
uv run python scripts/spec/check_contract_freeze.py          # CI: spec job and tests/contract
uv run python scripts/spec/check_contract_freeze.py --update # refresh after an additive change
```

It fails (exit 1) on a breaking change that neither bumps the major version of the affected contract
(a JSON schema's `schema_version` constant, or the MCP tool contract) nor matches an entry of
[deprecations.yaml](deprecations.yaml). Breaking means: a removed schema file, definition, property,
enum value, path, operation, parameter, response code, command, option spelling, choice, exit code,
MCP tool, resource template or prompt; a narrowed type; a field, parameter or request body that
becomes required; an object that starts rejecting additional properties; an MCP tool that stops
being read-only. Additions and widened types are reported as additive and pass. `--update` refuses
to rewrite the baseline while an unregistered breaking change exists.

The tests are in `tests/contract/test_contract_freeze.py` (one test per rule, plus the real baseline
and a tampered copy).

## Freeze rules

Each rule names the Master text it follows. Rules marked *clarification* fill a gap the Master leaves
open; they are derived from the cited sections, recorded in the internal decision register as
agent-recorded clarifications and apply until the maintainer confirms or changes them (the
confirmations are listed in [`specs/decision-confirmations.json`](../../../decision-confirmations.json)).

1. **Freeze point.** The v1 surface of release 1.0 is this baseline as refreshed in the 1.0.0 release
   commit, so it equals what 1.0.0 ships. Until then it follows `main`: additive changes refresh it
   (rule 4), breaking changes fail the check. *Follows* Master stage 29 ("Freeze API/schema v1",
   gate "final approval by maintainer. Only now complete project / release 1.0") and §16.1 ("1.0 GA —
   только финальный этап 29").
2. **Versions in the release commit.** `TOOL_VERSION` and every package version become `1.0.0` in the
   release commit, not before: *follows* §16.1 and stage 29. `CONTRACTS_VERSION` becomes `"1.0"` in the
   same commit; afterwards its minor version counts additive contract changes as today and its major
   version equals the product major version. *Clarification* DEC-016 (the Master names no contract-set
   version; derived from NFR-21, §19.10 and stage 29). The schema identifiers (`bugclone.*.v1`) do not
   change. `scripts/dev/release_dry_run.py` checks both; the steps are listed in
   [docs/operations/release.md](../../../../docs/operations/release.md#version-bumps-of-the-release-commit).
3. **Deprecation.** A v1 element is removed or changed incompatibly only in the next major version, with
   an RFC, a migration guide and an entry in [deprecations.yaml](deprecations.yaml): *follows* NFR-21
   ("backward compatibility of public schemas within major version") and §19.10 ("Major 2.x: только при
   необходимости несовместимого публичного контракта с RFC, migration guide и deprecation policy").
   Every deprecation is announced with its replacement in the CHANGELOG (`Deprecated`), the register
   and the [upgrade guide](../../../../docs/upgrade-guide.md): *follows* stage 17 ("deprecation window
   with migration docs"), §10.3 ("Semantic versioning and API changelog") and §20.7 ("deprecated IDs
   остаются в истории"). The window lasts at least two minor releases and at least six months after the
   release that announces the deprecation: *clarification* DEC-017 (the Master requires a window but
   sets no length).
4. **Additive changes.** Additions and widened types pass CI: *follows* NFR-21 and §19.10 ("Minor 1.x:
   обратносуместимые новые adapters/capabilities") and §6.2 (readers "могут игнорировать неизвестные
   неисполняемые поля совместимой minor version"). Every release refreshes the baseline with `--update`
   in its release commit, so the next release compares against what was shipped; `release_dry_run.py
   --final` fails while additive changes are missing from the baseline: *clarification* DEC-018
   (derived from §20.1, "при drift CI блокирует release", and §20.6, `spec-contract-check` "drift/
   compatibility checks, no silent narrowing").
5. **Direction of required fields.** A field, parameter or request body that becomes required is
   breaking for every surface except MCP tool outputs, REST response DTOs (`schemas/api/*Out.json`)
   included; such a change needs a major version or a register entry. *Clarification* DEC-019 (the
   Master does not distinguish readers from writers; derived from §20.6, "no silent narrowing", and
   NFR-21: the stricter reading cannot let a breaking change through).
6. **Security fixes.** A security fix that has to break a v1 contract is a compatibility break and a
   security exception (Master §20.7, level D2): it ships only with the maintainer's decision for that
   case, a register entry and an advisory. *Follows* §20.7 and Constitution II (§20.2, "Изменение
   security boundaries — только approved ADR").

The check enforces NFR-21 against this baseline. Declaring release 1.0 is not something this
directory or its tooling does.
