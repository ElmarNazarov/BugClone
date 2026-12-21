# Maintainer approval packet (SDD-01, SDD-09, SDD-11)

The release gate (`uv run python scripts/spec/check_traceability.py --release --scope full`) needs
decisions that only the maintainer takes (Master §20.6, Constitution, AGENTS.md). This page lists
what each decision covers and what to read first. The decisions are recorded with
[`scripts/spec/maintainer.py`](../../scripts/spec/README.md#maintainer-decisions-sdd-01-sdd-09-sdd-11),
which the maintainer runs; agents never run it.

Run the commands from the repository root, commit the result on a branch and merge it through a
pull request like any other change, so the decision has a reviewable diff and a commit.

## 1. Approve the Master revision and the Constitution (SDD-01)

| Item | Value |
|---|---|
| Master | [technical-specification.md](technical-specification.md), revision `2.2-draft` |
| Master digest | `ba1494fa0cdf0d50f593645c86e796d7f38394dd7d4d7e59f0a1413bca8f2481` (SHA-256, CRLF→LF), introduced by commit `c48fbf4` |
| Constitution | [`.specify/memory/constitution.md`](../../.specify/memory/constitution.md), digest `3b725f757881b48f79b58335cf301c020d2391b90ece667d47a7c34667ab97c7` |
| Conflict rule and scope | as stated in [revision-manifest.json](revision-manifest.json) |

Read before approving: the Master (scope, thresholds, privacy rules, support matrix §19.2) and the
Constitution. Approval means this text is the baseline every later change goes through §20.7 against.
The revision label stays `2.2-draft`; renaming it would need a re-baseline.

```sh
uv run python scripts/spec/maintainer.py approve-revision --maintainer <name>
```

The command refuses if the Master no longer matches the manifest digest.

## 2. Confirm the decision register and the ADRs (SDD-09)

[decisions.md](decisions.md) holds 14 decisions (DEC-001 to DEC-014, all level D1, taken while the
Master was turned into SDD artifacts) and 7 contract gaps (GAP-01 to GAP-07, all marked resolved).
[docs/adr/](../adr/README.md) holds 14 ADRs (0001 to 0014), all with status `accepted` written by
the authors, not by the maintainer.

Points that deserve a careful read:

* **DEC-014** realises the benchmark layout of Master §14.2 (`benchmarks/cases/<id>/`) as versioned
  suites under `benchmarks/suites/`. It was recorded by an automated agent as D1. If you consider it
  a change of a public structure (D2), raise a change request instead of confirming it.
* **DEC-010**: Kubernetes-native sandboxes are not implemented and are reported as unsupported; the
  Helm chart drives a dedicated runner host. This bounds what the cluster profile can claim.
* **ADR 0014**: Apache-2.0 and the dependency licence policy. The LGPL/MPL dependency question of
  NFR-30 is decided on its own evidence, not by confirming this ADR.

```sh
uv run python scripts/spec/maintainer.py confirm-decisions --maintainer <name>
```

## 3. Accept evidence (SDD-11)

Only evidence with result `pass` can be accepted; the tool refuses partial or failed evidence and
evidence whose file changed after it was recorded. List what waits:

```sh
uv run python scripts/spec/maintainer.py pending
```

and accept each item you have read:

```sh
uv run python scripts/spec/maintainer.py accept --maintainer <name> --id <ID> --ref <file> [--note "..."]
```

Accepting means you read the report and agree that it shows the requirement is met. If a report is
not convincing, do not accept it: ask for a re-run or a better measurement.

Partial or failed evidence is not accepted. It is fixed and recorded again. At the time of writing
that covers NFR-01, NFR-19, NFR-26, NFR-30, FP-29, BD-22, SDD-03, SDD-05, SDD-09, SDD-10, SDD-11 and
SDD-12.

## 4. Last: the release traceability (SDD-11)

When every other requirement is accepted, an agent regenerates the traceability report
(`scripts/spec/trace_report.py`) and records it; the maintainer accepts it last.
