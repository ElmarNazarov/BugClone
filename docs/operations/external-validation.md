# External validation (GA steps 8.3 and 8.4)

Before the final release, a person outside the project checks that BugClone can be installed and used
from the published documentation alone. This page is the checklist they follow and the template of
the report they hand back. It covers two GA steps:

* **8.3 Independent fresh install** (FP-30 "independent fresh installs", FT-26 "independent installer
  task completes"): install BugClone on a clean machine by following the documentation, without help
  from the authors.
* **8.4 Independent demo run**: on that installation, run the documented demos and compare what
  happens with what the documentation promises. The discovery gate of internal specification §21.11 (an independent
  user brings an allowed sample project of their own) is a separate step and is not covered here.

No external report exists yet. Agents never write, edit or complete one: the report is written by the
external person, and only the maintainer accepts it.

## Who can do it

* Someone who has not committed to the repository and was not part of the work under review.
* They use their own machine or a fresh VM that they control. They do not use a maintainer's workstation
  or a CI runner.
* They follow only the published documents: [README](../../README.md),
  [Getting started](../getting-started.md), [Troubleshooting](../troubleshooting.md) and the pages these
  link to. When they get stuck, they write down where and why, and only then ask for help. Help given
  is recorded in the report.

## Rules

* Use synthetic data only: the demo apps and fixtures that ship with BugClone. Do not use private code,
  real logs, credentials or production data.
* Never paste tokens, the operator token file, backup archives or capsule signing keys into the report.
* Record facts. Every step is `pass`, `fail` or `blocked` and comes with the observed output. A step
  that was skipped is reported as skipped, with the reason.
* Raw outputs (redacted terminal logs, `bugclone doctor --json`, demo summaries) go next to the report,
  not inside source files.

## Checklist

### 8.3 Fresh install

| # | Step | Documented in | Expected |
|---|---|---|---|
| 1 | Record the host: OS and version, CPU threads, RAM, free disk, Docker and Compose versions | [Getting started §1](../getting-started.md#1-requirements) | Host facts written down. Compare them with the NFR-01 profiles: small profile 4 threads/16 GiB, recommended 8 threads/32 GiB/100 GB |
| 2 | Start from a clean state: no earlier BugClone checkout, `~/.bugclone` or `bugclone/*` images | n/a | Confirmed (`docker images`, home directory) |
| 3 | Install the prerequisites listed for your OS | [Getting started §1](../getting-started.md#software) | Each tool installed at the documented version |
| 4 | Get the source or release artefacts and verify them as documented | [Getting started §2](../getting-started.md#2-install-bugclone), [Release procedure](release.md) | Checksums and, for a signed release, signatures verify |
| 5 | `uv sync --all-packages` and `just build-images` | [Getting started §2](../getting-started.md#2-install-bugclone) | Exit 0. Record the wall time |
| 6 | `uv run bugclone doctor` | [Getting started §4](../getting-started.md#4-step-by-step-with-the-cli) | No `blocked` check. Warnings are listed in the report |
| 7 | `just up` | [Getting started §3](../getting-started.md#3-quickstart-the-docker-stack-and-a-demo) | Every service healthy. API, Web UI and MCP reachable on 127.0.0.1 |
| 8 | Open the Web UI and sign in with the operator token as documented | [Getting started §3](../getting-started.md#3-quickstart-the-docker-stack-and-a-demo) | UI loads, no error page |

### 8.4 Demo run

| # | Step | Documented in | Expected |
|---|---|---|---|
| 9 | `just demo --yes` | [Getting started §3](../getting-started.md#3-quickstart-the-docker-stack-and-a-demo) | `VERIFIED_REPRODUCTION`, capsule exported and verified, offline replay reproduces, fix `VERIFIED_ON_PATCH` |
| 10 | `just demo --yes --case demo-api` and `--case demo-data-only` | [More demos and checks](../getting-started.md#more-demos-and-checks) | Same verdicts as step 9 |
| 11 | The other README demos you choose to run (`demo-screenshot`, `demo-webkit-only`, `demo-events`, `demo-fix-compare`, `demo-discovery`) | [README: Demos you can run](../../README.md#demos-you-can-run) | The outcome the README describes for each one |
| 12 | Walk through the CLI flow by hand, then `replay` and `verify-fix` the exported capsule | [Getting started §4–5](../getting-started.md#4-step-by-step-with-the-cli) | Exit codes as documented (`replay` 10, `verify-fix` 0) |
| 13 | `just down --volumes` | [Getting started §6](../getting-started.md#6-stop-and-clean-up) | No BugClone container, volume or sandbox left (`docker ps -a`, `docker volume ls`) |
| 14 | List every place where the documentation was wrong, unclear or missing | n/a | Findings with page and section |

## Report template

Copy this into a new file. Name it `external-validation-YYYY-MM-DD-<handle>.md`, where `<handle>`
is a short name the tester chooses (no e-mail address), and put it in [`docs/evidence/`](../evidence/).
Put raw outputs in `docs/evidence/data/external-validation-YYYY-MM-DD-<handle>/`. Submit it as a
pull request or send it to the maintainer, who commits it. List the new record in the table of
[docs/evidence/README.md](../evidence/README.md).

```markdown
# External validation report: fresh install and demos (GA 8.3, 8.4)

> Written by an external tester. Pending maintainer acceptance.

| Field | Value |
|---|---|
| Tester | <handle>; relation to the project: <none / other> |
| Date and duration | YYYY-MM-DD, <hours> |
| BugClone version | <release tag or commit SHA>, obtained from <release / source archive / clone> |
| Host | <OS and version>, <CPU model, threads>, <RAM GiB>, <free disk GB>, <physical / VM> |
| Docker | Engine <version>, Compose <version>, VM limits if any |
| Documents followed | README, docs/getting-started.md, ... (with commit SHA) |
| Help received | <none / what, when and from whom> |

## Results

| # | Step | Result (pass / fail / blocked / skipped) | Wall time | Notes and output file |
|---|---|---|---|---|
| 1 | Host facts | | | |
| ... | | | | |
| 14 | Documentation findings | | | |

## Demo verdicts

| Demo | Verdict reported | Capsule verified | Offline replay | Fix verdict |
|---|---|---|---|---|
| demo-order-system | | | | |

## Documentation findings

1. <page and section>: <what was wrong or missing>, <what you did instead>

## Statement

I followed only the documents listed above, used synthetic demo data only, and the results above
are what I observed.
```

## After the report arrives

* The maintainer reads the report and the raw outputs. They fix documentation or code through the
  normal pull request process and record the report as evidence for FP-30 and FT-26 with
  `scripts/spec/record_evidence.py`. Accepting it is the maintainer's step.
* A failed or blocked step is not overwritten. A new run after the fix gets a new, dated report.

## Automated variant: other projects and a clean host

On 2026-12-24 the maintainer decided that steps 8.3 and 8.4 may also run as an automated validation on the
maintainer's own other projects and on clean CI hosts, with an agent acting as an external user. This
section is that procedure. Two workflows automate it; each run leaves a report artifact. It does not
replace a report by a person (the checklist above): its results are recorded as automated agent records
pending maintainer acceptance.

| Part | Workflow | What it proves |
|---|---|---|
| Clean-host install | [fresh-install](../../.github/workflows/fresh-install.yml) (weekly, on documentation changes, on demand) | The commands of README and [Getting started](../getting-started.md), copied literally, install BugClone on an empty runner, run the demo and replay a sample capsule offline |
| Other projects | [external-validation](../../.github/workflows/external-validation.yml) (on its own changes, on demand) | BugClone onboards a service it has never seen, reproduces a defect to `VERIFIED_REPRODUCTION` with a negative control, exports, verifies and replays the capsule offline and verifies the fix |

### Rules

* **Public documentation only.** The workflows run the documented commands. When a documented step is
  missing or wrong, fix the documentation (and the product, test first), never the workflow.
* **Other projects are read only.** Clone them at a pinned commit; onboarding files, the defect and the
  fix live on a throwaway local branch of the clone and are never pushed. Never write into another
  project's working directory or repository.
* **Synthetic defects, clearly marked.** Every planted defect carries the marker
  `BUGCLONE-EXTERNAL-VALIDATION` in a comment. Synthetic data only: the dataset engine generates the rows.
* **Approvals are printed before they are decided.** The driver shows each approval's type, action,
  materials, destinations and scope hash, then decides it with the operator token through
  `POST /approvals/{id}/decide` ([REST API](../api.md)): the operator's decision for that run, like
  `just demo --yes`.
* **Facts, not verdicts.** Every step is recorded with its exit code; a case that stops early is
  reported where and why. A case is allowed to expect `not-verified` only for a documented limitation,
  and the check then fails on a `VERIFIED_REPRODUCTION`.
* **No local Docker on shared hosts with little disk.** Use GitHub-hosted runners; they are clean hosts.

### Checklist

#### Clean-host install

1. Dispatch `fresh-install` on the revision to check (`gh workflow run fresh-install.yml --ref <branch>`), or
   let the pull request run it.
2. In the `fresh-install-report` artifact check `report.md`: every step exit 0, demo summary with
   `VERIFIED_REPRODUCTION` (3/3, negative control `PASS`), a verified capsule, offline replay
   `VERIFIED_REPRODUCTION` and `VERIFIED_ON_PATCH`; `replay-sample.json` with `VERIFIED_REPRODUCTION`; no
   container left after `just down --volumes`.
3. Note the runner image, the tool versions (`host.txt`) and the run URL in the evidence record.

#### A new project case

1. Pick a small HTTP service of another project you may test, with a public repository. Prefer one with a
   PostgreSQL database: stateless services cannot get a dataset negative control
   ([known limitations](../known-limitations.md#reproduction-and-verification)).
2. Create `scripts/external-validation/cases/<case>/` ([format](../../scripts/external-validation/README.md)):
   `case.env` (repository, pinned commit, application directory, case text, `EXPECT`), `onboarding/`
   (`bugclone.app.yaml`, a `Dockerfile` if the project has none), an optional `onboarding.patch`, a
   `defect.patch` with the marker, `report.log` and `plan.yaml`
   ([Getting started §7](../getting-started.md#7-your-own-application)).
3. Check the patches apply on a fresh clone (`git apply --check`) and add the case to the workflow matrix.
4. Run `external-validation`. For each case read `steps.tsv` and `summary.json` in its artifact: verdict,
   verification (matched replays, negative control), minimal dataset, capsule, replay verdict and fix
   verdict.
5. For every problem: fix the documentation or the product (test first), or add it to
   [Known limitations](../known-limitations.md). Run the workflow again on the fixed revision.

#### The record

Write `docs/evidence/external-validation-YYYY-MM-DD.md`: who ran it (automated agent or person), on which
hosts, the exact commands (the workflows' `commands.log`), versions, run IDs and URLs, verdicts per case,
problems found and how each was handled. An agent's record says it is an automated agent record pending
maintainer acceptance; only the maintainer accepts it.

### A person instead of a runner

The same checklist works by hand: follow [Getting started](../getting-started.md) on your own machine,
then run `scripts/external-validation/validate_case.sh CASE_DIR OUT_DIR` against your stack (it needs
`git`, `jq` and `curl`), or type the commands from `commands.log` yourself. Record help you needed and
every place where the documentation was wrong.
