# BugClone

<p align="center"><img src="docs/assets/banner.svg" alt="BugClone: report, sandbox, oracle, minimal data, Bug Capsule" width="100%"></p>

<p align="center"><b>BugClone turns a bug report into a verified, replayable reproduction: a signed Bug Capsule that anyone can run again.</b></p>

<p align="center">
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/coverage.yml"><img alt="Coverage" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/coverage.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/codeql.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/spec-guard.yml"><img alt="Spec guard" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/spec-guard.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="Apache 2.0 licence" src="https://img.shields.io/badge/licence-Apache_2.0-15803D?style=flat-square"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/releases/tag/v1.0.0"><img alt="release 1.0.0" src="https://img.shields.io/github/v/release/ElmarNazarov/BugClone?style=flat-square&label=release&color=15803D"></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#see-it-in-action">Screenshots</a> ·
  <a href="#demos-you-can-run">Demos</a> ·
  <a href="#key-results">Results</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="docs/ru/quickstart.md">По-русски</a>
</p>

<p align="center">
  <img src="docs/assets/readme/hero-run.gif" alt="Animation of a BugClone run in the web UI: it waits for an approval, builds the sandbox, reduces the data, verifies and finishes with the verdict Verified reproduction" width="100%">
  <br><sub>A real run in the web UI, sped up: after a human approves it, BugClone builds the sandbox, shrinks the data, replays the bug in fresh runs and finishes with the verdict <b>Verified reproduction</b>. All data is synthetic.</sub>
</p>

> **Status: 1.0.0 released** on 2026-12-25: signed images, Helm chart, packages and SBOMs, see the
> [release notes](https://github.com/ElmarNazarov/BugClone/releases/tag/v1.0.0) and [Project status](#project-status).

## Install

BugClone 1.0.0 runs from its signed images on `ghcr.io`: no clone, no build. You need Docker (Desktop
4.30+ or Engine 24+ with Compose v2.24+) and `curl`; with [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
installed the installer also verifies the signature of every image.

```sh
curl -fsSLO https://raw.githubusercontent.com/ElmarNazarov/BugClone/main/scripts/install/install.sh
sh install.sh   # read it first; it checks the pinned images, starts the stack on 127.0.0.1 and writes ~/.bugclone/token
```

Then open the web UI at <http://127.0.0.1:7461> and sign in with the token from `~/.bugclone/token`
(API 7460, MCP 7462). The steps by hand, the CLI and the demo without a checkout, and what still needs
the source: [Install from the released images](docs/getting-started.md#install-from-the-released-images).
To build from source, see [Quick start](#quick-start).

## What it does

A bug report usually says *"it broke"*. Somebody then spends hours trying to make it happen again,
often without success. BugClone does that work for you and proves the result:

1. **You file a report**: a description, logs, a screenshot, an authorized source revision.
2. **BugClone builds an isolated copy** of the application in a sandbox with synthetic data, never
   your real customers' data.
3. **It reproduces the failure** and a **deterministic oracle** checks that it is the same failure,
   several times in fresh sandboxes, plus a negative control that must not fail.
4. **Only then is the case `VERIFIED`.** BugClone shrinks the data to the few rows that matter and
   packs everything into a **signed Bug Capsule**: a small file that replays the bug on another machine,
   offline.
5. **It checks fixes too.** Give it a patch and it tells you whether the bug is really gone, or whether
   the patch only hides the symptom.

> **A language model never decides the verdict.** Models may help to read reports and plan steps; only the
> deterministic oracle and the verification gate say `VERIFIED`.

```mermaid
flowchart LR
  R["Bug report<br/>text, logs, screenshot"] --> A["Analysis<br/>and plan"]
  A --> H{"Human<br/>approval"}
  H --> S["Sandbox<br/>reproduction"]
  S --> O{"Deterministic<br/>oracle"}
  O -->|same failure on every replay,<br/>negative control passes| V(["VERIFIED"])
  O -->|otherwise| N["Not verified:<br/>reasons reported"]
  V --> C["Signed<br/>Bug Capsule"]
  C --> P["Replay anywhere,<br/>offline"]
  C --> F["Check a fix"]
```

**Who it is for**

| You are | BugClone gives you |
|---|---|
| A developer | A failing test, a minimal dataset and a one-command replay instead of "cannot reproduce" |
| QA or support | Proof that a reported bug is real, attached to the ticket as one file |
| A team lead or manager | An answer to "is it real?" and "is it really fixed?" backed by evidence, not opinions |
| Security and compliance | Synthetic data only, sandboxes without internet access by default, signed artefacts, an audit log |

## See it in action

Every picture below is a real screenshot of the product, taken on a GitHub-hosted runner by the
[readme-screenshots](.github/workflows/readme-screenshots.yml) workflow after it ran the demos against
the local stack. The applications, orders and accounts are fictional.

<table>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/run-timeline.png" alt="Run timeline with all stages completed" width="100%"><br><sub><b>A run, stage by stage.</b> Intake, sanitizing, planning, approval, sandbox build, reduction, verification and packaging, with budgets and a live event log.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/run-oracle.png" alt="Oracle results table with failed API and database checks" width="100%"><br><sub><b>The oracle's evidence.</b> The API and the database both show 18 shipped against 15 ordered, while every precondition passed.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/run-dataset.png" alt="Dataset reduction from 1,054 rows to 4" width="100%"><br><sub><b>Minimal data.</b> 1,054 synthetic rows shrunk to the 4 that still trigger the bug. Raw values are never shown, only counts.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/capsule.png" alt="Bug Capsule page with signature details and replay command" width="100%"><br><sub><b>The signed Bug Capsule.</b> Ed25519 signature, export gate and the one-line command that replays it on another machine.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/fix-verified-on-patch.png" alt="Fix verification report: Verified on patch" width="100%"><br><sub><b>Is it really fixed?</b> The real fix: the bug is gone on the patch, the negative control passes and the old code still fails.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/fix-regression-found.png" alt="Fix verification report: Regression found" width="100%"><br><sub><b>A fix that only hides the symptom</b> (the API clamps the shown number) is caught: the database still over-ships.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/webkit-only-experiment.png" alt="Cross-browser experiment: WebKit reproduces, Chromium and Firefox do not" width="100%"><br><sub><b>Cross-browser lab.</b> The same case on three engines: only WebKit reproduces the bug; Chromium and Firefox do not.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/screenshot-oracle.png" alt="Oracle results for a case filed with a screenshot: UI, API and database checks" width="100%"><br><sub><b>From a screenshot.</b> A case filed with only a picture of the broken page becomes checks on the page, the API and the database.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/events-oracle.png" alt="Oracle results for a duplicated order event in microservices" width="100%"><br><sub><b>Microservices.</b> An order event delivered twice reserves the stock twice; the oracle sees it in the API and the database.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/runs-list.png" alt="Project runs list with one reproduction and four fix verifications" width="100%"><br><sub><b>All runs of a project.</b> One verified reproduction and four candidate fixes checked against its capsule.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/discovery-campaign.png" alt="Discovery campaign page: findings table with two Verified defect findings" width="100%"><br><sub><b>Finding bugs nobody reported.</b> A discovery campaign explores the app's REST API under approved business rules, with no hint of the planted defect. Two findings reach Verified defect; expected rejections are kept apart.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/discovery-finding.png" alt="Discovery finding page: allocated quantity exceeds the order quantity, status Verified defect" width="100%"><br><sub><b>A discovered defect.</b> The allocated quantity exceeds the ordered quantity after a sequence of actions. The finding links to its case and to the reproduction run that passed the verification gate.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/assets/readme/approvals.png" alt="Approvals page with a pending capsule export" width="100%"><br><sub><b>Humans stay in charge.</b> Risky steps wait for a person; each approval is bound to an exact scope hash and expires.</sub></td>
<td width="50%" valign="top"><img src="docs/assets/readme/audit.png" alt="Audit log of a project" width="100%"><br><sub><b>Everything is audited.</b> Who did what, to which object, and whether it was allowed.</sub></td>
</tr>
</table>

<details>
<summary><b>The same in the terminal (CLI output)</b></summary>

<br>

<img src="docs/assets/readme/cli-screenshot.png" alt="Terminal: summary printed by the screenshot demo" width="100%">
<sub>The summary printed at the end of <code>just demo-screenshot --yes</code>: verdict, 3/3 replays, minimal dataset, signed capsule, offline replay and fix verification.</sub>

<img src="docs/assets/readme/cli-fix-compare-report.png" alt="Terminal: fix comparison report of four candidate patches" width="100%">
<sub>The comparison written by <code>just demo-fix-compare --yes</code>: four candidate patches, one verdict each, with the product's reasons.</sub>

<img src="docs/assets/readme/cli-discovery.png" alt="Terminal: autonomous discovery run ending in VERIFIED" width="100%">
<sub><code>just demo-discovery</code>: a campaign explores an app it knows nothing about, two findings reach <code>VERIFIED_DEFECT</code>, and the same campaign on the fixed revision ends with no verified defect.</sub>

</details>

## Demos you can run

Each demo is one command against the local stack (`just up`) and uses only synthetic data. Each one also
runs in CI; the linked record has the job logs and numbers.

| Demo | One command | What happens | Record |
|---|---|---|---|
| <img src="docs/assets/readme/run-verification.png" alt="Verification gate: 3/3 runs matched, negative control passed" width="260"> | `just demo --yes` | **From report to verified fix.** A fictional shop ships 18 units of an order for 15. BugClone reproduces it, verifies it 3 of 3 times, shrinks the data, signs a capsule, replays it offline and confirms the fix. | [stack record](docs/evidence/stack-2026-11-29.md) |
| <img src="docs/assets/readme/screenshot-oracle.png" alt="Oracle checks on UI, API and database" width="260"> | `just demo-screenshot --yes` | **A screenshot becomes a reproduction.** The only evidence is a picture of the broken page; OCR and the planner turn it into checks on the UI, the API and the database. | [browser demos](docs/evidence/demo-19-8-browser-2026-12-23.md) |
| <img src="docs/assets/readme/webkit-only-experiment.png" alt="Cross-browser experiment result" width="260"> | `just demo-webkit-only --yes` | **A bug in one browser only.** The order form submits twice in WebKit. The cross-browser lab shows that WebKit reproduces it and Chromium and Firefox do not. | [browser demos](docs/evidence/demo-19-8-browser-2026-12-23.md) |
| <img src="docs/assets/readme/events-oracle.png" alt="Oracle checks of the events demo" width="260"> | `just demo --case demo-events --yes` | **An event bug in microservices.** BugClone's fault proxy turns one service answer into an HTTP 503, RabbitMQ delivers the event again and the stock is reserved twice. | [events demo](docs/evidence/demo-19-8-events-2026-12-23.md), [fault proxy](docs/evidence/demo-19-8-events-fault-proxy-2026-12-23.md) |
| <img src="docs/assets/readme/cli-fix-compare-report.png" alt="Fix comparison report" width="260"> | `just demo-fix-compare --yes` | **Comparing fixes.** Four candidate patches are checked against one capsule: one real fix, one that hides the symptom, one that breaks something else, one irrelevant. | [fix comparison](docs/evidence/demo-19-8-fix-compare-2026-12-23.md) |
| <img src="docs/assets/readme/discovery-campaign.png" alt="Discovery campaign with verified findings" width="260"> | `just demo-discovery --yes --approve-build-egress` | **Finding an unknown bug.** A discovery campaign explores an app under approved business rules, with no hint of the planted defect, and ends with a verified, signed capsule that replays on a fresh machine. | [discovery demo](docs/evidence/demo-19-8-discovery-2026-12-23.md) |
| | CI workflows [native-android-electron](.github/workflows/native-android-electron.yml), [native-ios-windows](.github/workflows/native-ios-windows.yml) | **Android, Electron, iOS and Windows.** These need an emulator, a simulator or MSVC, so they run on GitHub runners rather than with one local command. | [Android and Electron](docs/evidence/stage-22-android-electron-2026-12-22.md), [iOS and Windows](docs/evidence/stage-22-ios-windows-2026-12-22.md) |

More demo options: `just demo --list-cases` and [scripts/demo/README.md](scripts/demo/README.md).

## Key results

Measured on GitHub-hosted runners by the repository's own workflows. Each figure links to the record
with its run, and every record is an automated agent's record **pending maintainer acceptance**.

| What was measured | Result | Target | Record |
|---|---|---|---|
| Bugs reproduced and verified, BugCloneBench core suite | **0.906** (48 of 53) | ≥ 0.70 | [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md) |
| The same on the holdout set | **0.913** (21 of 23) | ≥ 0.70 | [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md) |
| False `VERIFIED` verdicts | **0** of 33 | 0 | [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md) |
| Fresh replays of verified capsules that match | **48** of 48 | ≥ 95 % | [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md) |
| Time to a verified reproduction, p95 | **78.0 s** | ≤ 900 s | [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md) |
| Planted bugs found and verified by discovery, DiscoveryBench | **24** of 24 | ≥ 60 % | [discovery recall](docs/evidence/discovery-recall-2026-12-22.md) |
| Discovery false positives on 25 bug-free scenarios | **0** | 0 | [discovery recall](docs/evidence/discovery-recall-2026-12-22.md) |
| Read API p95 at 50 concurrent clients, strict profile, 3 runs | **229 – 284 ms** | ≤ 500 ms | [operational targets](docs/evidence/stage-28-ops-targets-strict-2026-12-22.md) |
| Another worker takes over a crashed worker's run | **42 – 44 s** | ≤ 5 min | [operational targets](docs/evidence/stage-28-ops-targets-strict-2026-12-22.md) |
| Screenshot demo, report to verified capsule and fix (2 runs) | **128 – 134 s**; data 1,054 → 4 rows; capsule about 34 KB | — | [browser demos](docs/evidence/demo-19-8-browser-2026-12-23.md) |

The overall BugCloneBench report is `INCOMPLETE`, not PASS, because one gate (`nfr.engine`) is not measured
by that workflow; see the [FP-29 record](docs/evidence/fp29-bugclone-bench-2026-12-22.md).

## Quick start

From source (to run the released images without a checkout, see [Install](#install)). You need Docker (Desktop or Engine with Compose v2), [uv](https://docs.astral.sh/uv/),
[just](https://just.systems/) and Git. Node.js 24 and pnpm 10 are needed only for Web UI or TypeScript SDK work.

```bash
git clone https://github.com/ElmarNazarov/BugClone.git bugclone && cd bugclone
uv sync --all-packages   # install the Python workspace and the bugclone CLI
just build-images        # build the bugclone/*:dev images locally (nothing is pushed)
just up                  # start the local stack; every port is bound to 127.0.0.1
just demo --yes          # report -> reproduction -> VERIFIED -> signed capsule -> verified fix
just down                # stop the stack and keep the data volumes
```

Then open the web UI at <http://127.0.0.1:7461> (API 7460, MCP 7462). The step-by-step guide is
[Getting started](docs/getting-started.md); in Russian, [docs/ru/quickstart.md](docs/ru/quickstart.md).
A team deployment with PostgreSQL, Temporal, OIDC, TLS and Helm is described in the
[operator guide](docs/operator-guide.md).

## How it is built

```mermaid
flowchart TB
  subgraph Clients
    W["Web UI<br/>(English, Russian)"]
    CLI["CLI bugclone"]
    SDK["Python and<br/>TypeScript SDKs"]
    MCP["MCP server"]
    EXT["Capture<br/>extension"]
  end
  Clients --> API["REST API /api/v1<br/>one permission model, audit"]
  API --> DB[("Metadata<br/>SQLite or PostgreSQL")]
  API --> ART[("Artifact store")]
  API --> ORC["Orchestrator worker<br/>durable workflow"]
  ORC --> RUN["Runner launcher"]
  RUN --> SB["Sandboxes without internet<br/>app, database, browsers, devices"]
  ORC --> ENG["Data engine (Rust)<br/>synthesis and reduction"]
  ORC --> OR{"Deterministic oracle<br/>and verification gate"}
  OR --> CAP["Signed Bug Capsule"]
```

<details>
<summary><b>Repository map and key decisions</b></summary>

| Path | Contents |
|---|---|
| `apps/` | REST API, CLI, Web UI (Next.js), browser capture extension |
| `packages/` | Shared contracts (`packages/domain`, `schemas/` is generated), oracle, capsule, privacy, discovery, SDKs, Rust engine |
| `workers/` | Orchestrator (durable workflows), runner launcher, media worker (OCR, video frames) |
| `adapters/`, `integrations/` | App, datastore, dependency and device adapters; GitHub Action |
| `examples/` | Fictional demo applications with planted defects |
| `benchmarks/` | BugCloneBench, DiscoveryBench and NFR measurements |
| `infrastructure/` | Dockerfiles, Compose, Helm, observability |
| `specs/`, `docs/` | Feature specs, plans and tasks; user, operator and architecture docs, ADRs, evidence |

Key decisions are ADRs in [docs/adr](docs/adr/README.md) (requirement clarifications are kept in the
maintainers' internal decision register): sandboxes are Docker containers on
internal networks without egress (ADR 0004), synthetic data only by default (ADR 0006), oracle-only
verdicts (ADR 0007), the capsule format with an Ed25519 signature and offline replay (ADR 0008), MCP where
humans approve and MCP never does (ADR 0009), additive versioning within a major version (ADR 0013).

Checks for contributors: `just check`, `just test-unit`, `just test-integration`, `just e2e`,
`just spec-trace`.

</details>

## Documentation

| Topic | Read |
|---|---|
| First steps | [Getting started](docs/getting-started.md) · [Быстрый старт (RU)](docs/ru/quickstart.md) · [Concepts](docs/concepts.md) |
| Using it | [CLI](docs/cli.md) · [REST API](docs/api.md) · [Discovery](docs/discovery.md) · [Visual lab](docs/visual-lab.md) · [Offline replay](docs/offline-replay.md) · [Troubleshooting](docs/troubleshooting.md) |
| The capsule | [Bug Capsule format](docs/capsule-format.md) · [Fix proposals](docs/fix-proposals.md) |
| Running it | [Operator guide](docs/operator-guide.md) · [Backup and restore](docs/backup-restore.md) · [Upgrade guide](docs/upgrade-guide.md) |
| Trust | [Security model](docs/security-model.md) · [Data governance](docs/data-governance.md) · [SECURITY.md](SECURITY.md) |
| Honest limits | [Known limitations](docs/known-limitations.md) · [Compatibility matrix](docs/compatibility-matrix.md) · [Support policy](docs/support-policy.md) |
| Evidence | [Benchmarks](docs/benchmark.md) · [Evidence records](docs/evidence/README.md) · [Changelog](CHANGELOG.md) |
| Contributing | [CONTRIBUTING.md](CONTRIBUTING.md) · [Implementation guide](docs/architecture/implementation-guide.md) · [ADRs](docs/adr/README.md) · [Requirements index](specs/requirements.yaml) |

## Project status

**Release 1.0.0** was published on 2026-12-25 after the release gate passed: every core requirement is
covered by tests or by evidence the maintainer accepted, and every decision and ADR is confirmed. The
images (linux/amd64), the Helm chart and every release asset are signed keylessly with cosign and ship
with SBOMs; `verify-release.py` in the release checks them. The fresh install from the public
documentation and the reproductions on other projects are recorded in
[external validation](docs/evidence/external-validation-2026-12-24.md); the review behind 1.0 is the
project owner's, not a third party's.

Android SDK, Xcode, MSVC, Kubernetes and gVisor profiles return a typed `BLOCKED` result on hosts that
lack them, never a simulated success. What this release does not do yet is listed in
[Known limitations](docs/known-limitations.md); what has actually been tested is in the
[compatibility matrix](docs/compatibility-matrix.md).

## Contributing and security

Start with [CONTRIBUTING.md](CONTRIBUTING.md): it holds the workflow and the engineering rules for
contributors and coding agents. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Licence

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
