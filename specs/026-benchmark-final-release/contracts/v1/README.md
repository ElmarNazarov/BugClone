# Public contract baseline v1 (freeze proposal)

Status: **proposed**. This directory is the v1 baseline of BugClone's public contracts and the tool
that keeps them backward compatible. Declaring it the 1.0 freeze is a maintainer decision (Master
§20.7, D2); nothing here records that decision.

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

## Proposed for the maintainer's decision

1. **Freeze point.** Accept this baseline (contract set 0.13, generated on 2026-12-23 from
   `origin/main` 709f7198) as the v1 surface of release 1.0, or name the revision to regenerate it
   from.
2. **Contract set version.** `CONTRACTS_VERSION` is 0.13 and `TOOL_VERSION` is 0.9.0. Proposal: set
   `CONTRACTS_VERSION = "1.0"` and `TOOL_VERSION = "1.0.0"` in the release commit of 1.0; minor
   contract versions then count additive changes as today. Not changed in this pull request.
3. **Deprecation window.** The Master requires a deprecation policy but sets no length. Proposal: a
   deprecated element stays available for at least two minor releases and at least six months after
   the release that announces it, and is removed only in the next major version; every deprecation
   gets a register entry, a CHANGELOG `Deprecated` line and a section in the
   [upgrade guide](../../../../docs/upgrade-guide.md).
4. **Additive drift.** Proposal: additive changes do not fail CI, but a release refreshes the baseline
   with `--update` so the next release compares against what was shipped.
5. **Direction of required fields.** The check treats a newly required field as breaking for every
   schema except MCP tool outputs (it cannot tell readers from writers in general). A REST response
   DTO that gains a required field therefore needs a register entry or a decision to relax the rule
   for `schemas/api/*Out.json`.

Until these are decided, the check enforces NFR-21 against this baseline; it does not declare release
1.0 or a support window.
