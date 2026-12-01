# Getting started

This guide installs BugClone on one workstation, starts the local single-user stack and reproduces
the planted bug in the demo order system: an order for 15 units that ends up "Shipped 18 / Ordered
15". At the end you have a verified Bug Capsule that you can replay without any AI service.

The local profile is meant for **your own code on your own machine**. It binds every port to
127.0.0.1 and lets the BugClone worker control your Docker daemon; read the
[security model](security-model.md#local-trusted-profile) before pointing it at code you do not
trust.

## 1. Requirements

### Host profile (NFR-01)

| Profile | CPU | Memory | Free disk | Use |
|---|---|---|---|---|
| Recommended | 8 threads | 32 GiB | 100 GB | the full local stack with parallel runs, discovery campaigns and the browser runner |
| Small demo | 4 threads | 16 GiB | 20 GB | the demo reproduction in this guide, one run at a time |

Below the small profile BugClone may still start, but runs and campaigns are not expected to be
comfortable, and the full stack with parallel runs is not supported on an 8 GiB machine. On Windows
and macOS, give the Docker Desktop VM most of that memory (Settings → Resources). `bugclone doctor`
checks Docker, Compose, ports and free disk space (blocked below 5 GiB, a warning below 20 GiB; see
section 3), but not CPU or memory.

### Software

| Component | Version | Notes |
|---|---|---|
| Docker | Docker Desktop 4.30+ (Windows, macOS) or Docker Engine 24+ with Compose v2.24+ (Linux) | Linux containers, memory as in the host profile above. |
| Python | 3.12 | Managed by `uv`; you do not need a system Python. |
| uv | 0.11 or newer | Python package and environment manager. |
| Node.js and pnpm | Node 24 LTS or newer, pnpm 10 | Only needed to build the Web UI and the browser runner from source. |
| Git | 2.40 or newer | Source revisions are read with `git archive`; nothing in the repository is executed on the host. |
| Disk | see the host profile | Images, the content-addressed artifact store and sandbox volumes. |

Optional: `just` (task runner used in the examples) and a Rust toolchain (only to build the
constraint engine from source; release images contain it).

### Windows

1. Install Docker Desktop with the WSL 2 backend and make sure `docker version` shows a Linux
   server.
2. Install uv: `winget install --id astral-sh.uv` (or follow the uv documentation).
3. Install Git for Windows, and optionally Node.js LTS and `corepack enable` for pnpm.
4. Use PowerShell or Windows Terminal. Paths in this guide use `/`; PowerShell accepts both.

If your organization enforces Windows Application Control and Python fails with
`DLL load failed ... Application Control policy`, see
[Troubleshooting](troubleshooting.md#windows-application-control).

### macOS

1. Install Docker Desktop (Apple silicon or Intel). Allocate memory as in the host profile above.
2. `brew install uv git` and, optionally, `brew install node just` followed by `corepack enable`.

### Linux

1. Install Docker Engine and the Compose plugin from your distribution or Docker's repositories, and
   add your user to the `docker` group (log out and in again). Note that membership in the `docker`
   group is equivalent to root on that host.
2. Install uv with your package manager or the official installer, plus Git.

## 2. Install BugClone

Version 0.9.0 is a release candidate built from source. Released versions publish pinned packages
and images; the release notes contain the exact install command for each version. The project has
no public repository address yet: clone from the location your maintainer gives you (shown below as
`<repository-url>`), or start from an unpacked source archive.

```sh
git clone <repository-url> bugclone
cd bugclone
uv sync --all-packages                        # Python workspace, including the bugclone CLI
pnpm install                                  # TypeScript workspace (Web UI, browser runner, SDK)
uv run python scripts/dev/build_images.py     # bugclone/*:dev images
uv run bugclone --version
```

When working from a source checkout, prefix the commands below with `uv run` (for example
`uv run bugclone doctor`), or activate the environment (`.venv/bin/activate`, or
`.venv\Scripts\Activate.ps1` on Windows).

## 3. Check the host

```sh
bugclone doctor
```

`doctor` checks the Docker daemon and Compose version, free disk space, port availability
(7460–7462), the runner images, browser support, the engine binary, the configured model provider
and the storage location. It never prints secrets. Every check reports `ok`, `warning` or
`blocked` together with a remediation hint; add `--json` for machine-readable output.

## 4. Initialize and start

```sh
bugclone init --profile local-trusted
bugclone up
```

`init` creates `~/.bugclone` (or `BUGCLONE_HOME`), the artifact store, a signing key for download
links and a bootstrap API token in `~/.bugclone/token` (file permissions restricted to your user).
`up` starts the pinned Compose stack: PostgreSQL for metadata, the migration job, the API on
<http://127.0.0.1:7460>, the worker and the Web UI on <http://127.0.0.1:7461>.

By default BugClone uses the `mock` model provider: no request leaves your machine and planning
relies on deterministic rules. To use a local model, set `BUGCLONE_LLM_PROVIDER=ollama` and
`BUGCLONE_LLM_MODEL` before `bugclone up`; external providers require an explicit project approval
(see [Security model](security-model.md#ai-boundary)).

## 5. Reproduce the demo bug

The demo order system ships two commits: the first contains the overshipment bug, the second is
the fix. A helper creates a local Git repository with both commits and prints their SHAs:

```sh
uv run python scripts/demo/setup_demo_repos.py
```

Then follow the main scenario (replace `<…>` with the values printed by each command). The
evidence is a screenshot of the order page that shows "Shipped 18 / Ordered 15"; any PNG or JPEG
you took of the demo works, and BugClone scans it for secrets before anything else sees it.

```sh
bugclone project create --name demo
bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <bugged-sha>
bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
bugclone case attach <case-id> ./evidence.png --role screenshot
bugclone plan <case-id> --json
```

`plan` returns the observations BugClone extracted (the visible "Shipped 18 / Ordered 15"), the
matched API operation and a test plan. Launching a plan needs your approval because it starts
containers from your source:

```sh
bugclone approval list --case <case-id>
bugclone approval review <approval-id>      # interactive: shows what will run, then approve or reject
bugclone run <case-id> --data-mode synthetic-only
bugclone events <run-id> --follow
```

The event stream shows the stages: provisioning, baseline, dataset search and reduction,
verification in three fresh sandboxes plus a negative control, packaging. Expect a few minutes on
the first run while images are prepared.

```sh
bugclone status <run-id> --json            # "verdict": "VERIFIED_REPRODUCTION"
bugclone report <run-id> --format json
bugclone export <run-id> --output bugclone-demo.bcz
```

`export` asks for a second approval (capsule export) and runs the privacy gate before writing the
file.

## 6. Replay and verify the fix

```sh
bugclone capsule inspect ./bugclone-demo.bcz      # JSON summary, nothing is executed
bugclone replay ./bugclone-demo.bcz               # exit code 10: defect reproduced
bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <fixed-sha>
bugclone verify-fix ./bugclone-demo.bcz --source <fixed-source-id>   # exit code 0: fix verified
```

`replay` works without the API, without a model provider and without the original data. Exit codes
are listed in the [CLI reference](cli.md#exit-codes).

## 7. Stop and clean up

```sh
bugclone gc --dry-run      # lists expired sandboxes, volumes and artifacts that would be removed
bugclone down              # stops the stack; data in ~/.bugclone and the named volumes is kept
```

`gc` always defaults to a dry run and only touches resources owned by your BugClone installation;
`bugclone gc --help` shows how to apply the listed plan.

## Next steps

* Learn the vocabulary in [Concepts](concepts.md).
* Connect an AI coding agent through [MCP](cli.md#mcp-server).
* Explore an application without a bug report with [Autonomous discovery](discovery.md).
* Deploy for a team with the [Operator guide](operator-guide.md).
