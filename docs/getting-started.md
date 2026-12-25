# Getting started

This guide installs BugClone on one workstation, starts the local single-user Docker stack and runs
a demo from a bug report to a verified fix. The default demo is the order system's planted bug: an
order for 15 units ends up "Shipped 18 / Ordered 15". At the end you have a verified, signed Bug
Capsule that replays without any AI service, and a fix verified against it.

The local profile is meant for **your own code on your own machine**. It binds every port to
127.0.0.1 and lets the BugClone worker control your Docker daemon; read the
[security model](security-model.md#local-trusted-profile) before pointing it at code you do not
trust.

## 1. Requirements

### Host profile (NFR-01)

| Profile | CPU | Memory | Free disk | Use |
|---|---|---|---|---|
| Recommended | 8 threads | 32 GiB | 100 GB | the full local stack with parallel runs, discovery campaigns and the browser runner |
| Small demo | 4 threads | 16 GiB | 20 GB | the demos in this guide, one run at a time (`just up --small`) |

Below the small profile BugClone may still start, but runs and campaigns are not expected to be
comfortable, and the full stack with parallel runs is not supported on an 8 GiB machine. On Windows
and macOS, give the Docker Desktop VM most of that memory (Settings → Resources). `bugclone doctor`
reports the host's CPU threads and memory, the CPUs and memory the Docker engine can use (`docker
info`; on Windows and macOS that is the Docker Desktop VM) and the free disk space, and compares them
with both profiles: below the recommended profile it says so, below the small profile it warns
(`experimental`) with a remediation. Disk space below 5 GiB blocks, below 20 GiB warns. A small host
never fails `doctor` on its own: smaller cases can still run.

### Software

| Component | Version | Notes |
|---|---|---|
| Docker | Docker Desktop 4.30+ (Windows, macOS) or Docker Engine 24+ with Compose v2.24+ (Linux) | Linux containers, memory as in the host profile above. |
| Python | 3.12 | Managed by `uv`; you do not need a system Python. |
| uv | 0.11 or newer | Python package and environment manager. |
| just | 1.20 or newer | Task runner; every command below is a `just` recipe (see the `justfile`). |
| Git | 2.40 or newer | Source revisions are read with `git archive`; nothing in the repository is executed on the host. |
| Node.js and pnpm | Node 24 LTS or newer, pnpm 10 | Only to develop the Web UI or the TypeScript SDK; the images build them inside Docker. |
| Disk | see the host profile | Images, the content-addressed artifact store and sandbox volumes. |

A Rust toolchain is optional: the images contain the constraint engine.

### Windows

1. Install Docker Desktop with the WSL 2 backend and make sure `docker version` shows a Linux
   server.
2. Install uv and just: `winget install --id astral-sh.uv` and `winget install --id Casey.Just`.
3. Install Git for Windows.
4. Use PowerShell or Windows Terminal. The `justfile` runs its recipes with PowerShell on Windows.

If your organization enforces Windows Application Control and Python fails with
`DLL load failed ... Application Control policy` or `Failed to query Python interpreter ... (os error
4551)`, see [Troubleshooting](troubleshooting.md#windows-application-control).

### macOS

1. Install Docker Desktop (Apple silicon or Intel). Allocate memory as in the host profile above.
2. `brew install uv just git`.

### Linux

1. Install Docker Engine and the Compose plugin from your distribution or Docker's repositories, and
   add your user to the `docker` group (log out and in again). Membership in the `docker` group is
   equivalent to root on that host.
2. Install uv, just and Git with your package manager or the official installers. On Ubuntu 24.04 or
   newer and Debian 13 or newer:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh    # installs uv to ~/.local/bin
   sudo apt-get install -y just git
   ```

   Open a new shell (or add `~/.local/bin` to `PATH`) so that `uv` is found. Older distributions
   without a `just` package: see the [just installation guide](https://just.systems/man/en/packages.html).

## Install from the released images

The quickest way to try BugClone: the stack runs from the signed 1.0.0 images on
`ghcr.io/elmarnazarov/bugclone/*`, with no clone of the repository and no image build. You need Docker
(see [Software](#software)) and `curl`. With [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
installed, every image signature is verified before anything starts. On Windows run the commands in Git
Bash or WSL. The images are built for linux/amd64; on Apple silicon Docker Desktop runs them under
emulation.

```sh
curl -fsSLO https://raw.githubusercontent.com/ElmarNazarov/BugClone/main/scripts/install/install.sh
less install.sh     # a short POSIX script: read it before you run it
sh install.sh       # add --require-signatures to refuse a start without cosign
```

`install.sh` (`--help` lists its options):

1. downloads [`compose.release.yaml`](../infrastructure/compose/compose.release.yaml) at the release tag
   (for 1.0.0 from `main`, because the file was added after the tag) to `~/.bugclone/release/compose.yaml`.
   It runs the same services with the same settings as the local stack of this guide, but pins every
   BugClone image by version tag and digest and needs no file of the repository;
2. checks that every BugClone image in it is `ghcr.io/elmarnazarov/bugclone/<name>:1.0.0@sha256:<digest>`
   and that it runs no other image than the pinned PostgreSQL;
3. verifies each image with `cosign verify` against the identity of the release workflow of the tag
   (`https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/v1.0.0`, issuer
   `https://token.actions.githubusercontent.com`), the check `verify-release.py` makes. Without cosign it
   prints a warning and goes on;
4. pulls the sandbox images (`runner`, `browser-runner`, `media-tools`, `fault-proxy`; about 1.3 GB
   compressed) by digest, so the worker never runs an unpinned image;
5. runs `docker compose up -d --wait` (every port on 127.0.0.1) and mints a personal operator token inside
   the API container into `~/.bugclone/token` (mode 0600, never printed);
6. checks the API, the Web UI and the MCP endpoint and prints them.

Open the Web UI at <http://127.0.0.1:7461> and sign in with the token from `~/.bugclone/token`. The API
is <http://127.0.0.1:7460>, the MCP server <http://127.0.0.1:7462/mcp> (bearer token). Stop the stack with
`docker compose -p bugclone -f ~/.bugclone/release/compose.yaml down` (`--volumes` also deletes the
data). The [quick-install workflow](../.github/workflows/quick-install.yml) runs exactly these steps on a
clean runner.

### The same steps by hand

```sh
mkdir -p ~/.bugclone/release && cd ~/.bugclone/release
curl -fsSL -o compose.yaml https://raw.githubusercontent.com/ElmarNazarov/BugClone/main/infrastructure/compose/compose.release.yaml
pin() { grep -Eo "ghcr.io/elmarnazarov/bugclone/$1:[^ ]+" compose.yaml; }
for name in api worker web mcp runner browser-runner media-tools fault-proxy engine; do   # needs cosign
  cosign verify --certificate-identity https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/v1.0.0 \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com "$(pin $name)" > /dev/null && echo "OK $name"
done
for name in runner browser-runner media-tools fault-proxy; do docker pull -q "$(pin $name)"; done
export BUGCLONE_DOCKER_GID=$(stat -c %g /var/run/docker.sock)   # Linux only; Docker Desktop uses 0
docker compose -f compose.yaml up -d --wait
(umask 077; docker compose -f compose.yaml exec -T api sh -c \
  'python /usr/local/lib/bugclone/operator_token.py | python -c "import json, sys; print(json.load(sys.stdin)[\"token\"])"' \
  > ~/.bugclone/token)
```

The bootstrap token never leaves the API container: `operator_token.py` calls the API over loopback and
returns a revocable personal token (30 days) that is written straight to the file.

### Quick check

```sh
curl -fsS http://127.0.0.1:7460/readyz
printf 'Authorization: Bearer %s\n' "$(cat ~/.bugclone/token)" | curl -fsS -H @- http://127.0.0.1:7460/api/v1/me
```

The token goes to `curl` on standard input, so it does not appear in the process list.

### The CLI without the repository

The images contain the API, the worker, the Web UI and the MCP server, but not the `bugclone` CLI, and
the 1.0.0 packages are not on PyPI. The CLI and its three BugClone dependencies are release assets; install
those four files directly (a local file cannot be replaced by a package of the same name from an index):

```sh
mkdir bugclone-cli && cd bugclone-cli
base=https://github.com/ElmarNazarov/BugClone/releases/download/v1.0.0
for p in cli sdk capsule domain; do curl -fsSLO "$base/bugclone_$p-1.0.0-py3-none-any.whl"; done
curl -fsSLO "$base/SHA256SUMS" && sha256sum --check --ignore-missing SHA256SUMS
uv tool install ./bugclone_cli-1.0.0-py3-none-any.whl --with ./bugclone_sdk-1.0.0-py3-none-any.whl \
  --with ./bugclone_capsule-1.0.0-py3-none-any.whl --with ./bugclone_domain-1.0.0-py3-none-any.whl
bugclone me
```

`SHA256SUMS` itself is signed: `verify-release.py` from the same release checks it and every asset
([Verifying a release](operations/release.md#verifying-a-release-users)). The CLI reads the token from
`~/.bugclone/token`, so [section 4](#4-step-by-step-with-the-cli) and
[section 7](#7-your-own-application) work against this stack without `uv run`.

### The demo

The demo apps (`examples/`) and the demo script are not in the images. They come from the source
archive of the release, which needs [uv](#software) and Git but builds no image; the demo then runs
against the stack you installed:

```sh
pin() { grep -Eo "ghcr.io/elmarnazarov/bugclone/$1:[^ ]+" ~/.bugclone/release/compose.yaml; }
export BUGCLONE_ENGINE_IMAGE=$(pin engine) BUGCLONE_RUNNER_IMAGE=$(pin runner) BUGCLONE_BROWSER_IMAGE=$(pin browser-runner)
curl -fsSL https://github.com/ElmarNazarov/BugClone/archive/refs/tags/v1.0.0.tar.gz | tar -xz
cd BugClone-1.0.0
uv sync --all-packages
uv run python scripts/demo/run_demo.py --yes
```

The three variables point the host side of the demo (offline replay of the capsule) at the released
images instead of locally built ones. `--case` picks another demo app (`--list-cases`).

### What still needs the source

* the demos, the benchmark and the `just` recipes (`examples/`, `scripts/`): the release source archive
  as above;
* replaying a `.bcz` file on the host (`bugclone replay capsule.bcz`) needs the `bugclone-orchestrator`
  package and its dependencies, that is the Python workspace (`uv sync --all-packages`). The CLI from the
  four wheels verifies capsules (`bugclone capsule verify`) and replays them on the stack
  (`bugclone replay <capsule-id>`);
* lite mode and the observability, team and small-profile overlays: they extend `compose.local.yaml` and
  read files of the repository (see [infrastructure/compose](../infrastructure/compose/README.md)); the
  team deployment with the published chart is described in the [operator guide](operator-guide.md);
* building your own images or changing BugClone: the rest of this guide.

## 2. Install BugClone

This guide builds BugClone from source. Release 1.0.0 also publishes signed images on
`ghcr.io/elmarnazarov/bugclone/*` (to run them without a checkout see
[Install from the released images](#install-from-the-released-images)), a Helm chart and packages; the
[release notes](https://github.com/ElmarNazarov/BugClone/releases/tag/v1.0.0) list them and explain how
to verify them. Clone the public repository (or start from an unpacked source archive):

```sh
git clone https://github.com/ElmarNazarov/BugClone.git bugclone
cd bugclone
```

Then install the Python workspace (including the `bugclone` CLI) and build the images
(`bugclone/*:dev`; the first build takes several minutes, later builds reuse the layer cache):

<!-- install-smoke: install -->
```sh
uv sync --all-packages
just build-images
```

## 3. Quickstart: the Docker stack and a demo

Start the stack. `just up` runs `docker compose up --wait` on
`infrastructure/compose/compose.local.yaml`, waits until every service is healthy, prints the
endpoints and writes a personal operator token to `{BUGCLONE_HOME}/token` (default
`~/.bugclone/token`, never printed):

<!-- install-smoke: up -->
```sh
just up
```

The API listens on <http://127.0.0.1:7460>, the Web UI on <http://127.0.0.1:7461> and the MCP
server on <http://127.0.0.1:7462/mcp>.

Run the demo. `just demo` files the synthetic bug report, analyzes it, runs the reproduction in
sandboxes, exports and verifies the capsule, replays it offline and verifies the fix:

<!-- install-smoke: demo -->
```sh
just demo --yes
```

BugClone never acts on its own where a person must decide. Each approval (launch the plan, let the
image build download dependencies, export the capsule) is printed with its scope and scope hash
before it is decided. Without `--yes` the demo asks you on the terminal; `--yes` is your decision to
approve exactly the printed scopes. The summary at the end shows the verdicts
(`VERIFIED_REPRODUCTION`, `VERIFIED_ON_PATCH`), the minimal dataset, the capsule and the time of each
step.

Stop the stack when you are done. `just down` keeps the data volumes; `--volumes` deletes them as
well, together with any sandbox the worker left behind:

<!-- install-smoke: down -->
```sh
just down --volumes
```

### More demos and checks

| Command | What it does |
|---|---|
| `just demo --list-cases` | Lists the demo apps. |
| `just demo --yes --case demo-api` | An API-only Node.js service: `GET /invoices/2077/total` answers 500 `TOTAL_OVERFLOW`. |
| `just demo --yes --case demo-data-only` | A data-only report tool: revenue counts split payments twice. |
| `just demo --yes --case warehouse-crm` | An API with synthetic role accounts: a second reservation over-allocates an order. |
| `just demo-fix-compare --yes` | Patch comparison: one capsule of the order demo, four candidate fixes, one `VERIFY_FIX` run each; writes `build/fix-compare/comparison.md` with each fix verdict and its reasons ([scripts/demo/README.md](../scripts/demo/README.md#fix_comparepy-just-demo-fix-compare)). |
| `just up --observability` | Adds the OpenTelemetry Collector, Prometheus (127.0.0.1:9090) and Grafana (127.0.0.1:3000); set `GF_ADMIN_PASSWORD` first. |
| `just up --small` | The small host profile: four CPU threads, memory limits, one run at a time. |
| `just stack-status` | Service states, endpoints and readiness. |
| `just e2e` | The end-to-end tests on throw-away stacks (`bctest-*` projects, ephemeral ports); about an hour. |
| `just evidence` | Runs the demo end-to-end test and writes host facts, timings and results to `build/evidence/`. |

Every recipe reads `BUGCLONE_STACK_PROJECT` (compose project, default `bugclone`) and
`BUGCLONE_HOME`. Set `BUGCLONE_API_PORT`, `BUGCLONE_WEB_PORT` and `BUGCLONE_MCP_PORT` to other ports,
or to an empty value for ephemeral ports, when 7460–7462 are taken.

By default BugClone uses the `mock` model provider: no request leaves your machine and planning
relies on deterministic rules. To use a local model, set `BUGCLONE_LLM_PROVIDER=ollama` and
`BUGCLONE_LLM_MODEL` before `just up`; external providers require an explicit project approval (see
[Security model](security-model.md#ai-boundary)).

### Lite mode without the Docker stack

`just up-lite` starts the API and the worker as local processes (SQLite metadata, filesystem artifact
store in `{BUGCLONE_HOME}`); `just down-lite` stops them. Sandboxes still run in Docker. Lite mode
suits a quick look at the CLI and the API; the Web UI and the MCP server run only in the Docker stack.

## 4. Step by step with the CLI

The demo script uses the same public API as the `bugclone` CLI. To walk through the flow yourself
against the running stack, prefix the commands with `uv run` (or activate `.venv`). Check the host
first:

```sh
uv run bugclone doctor
```

`doctor` checks the Docker daemon and Compose version, CPU threads and memory of the host and of
the Docker engine against the NFR-01 profiles, free disk space, port availability (7460–7462), the runner images, the engine binary, the configured model provider and the storage
location. It never prints secrets; every check reports `ok`, `warning` or `blocked` with a
remediation hint (`--json` for machine-readable output).

The demo order system ships two commits: the first contains the overshipment bug, the second the
fix. A helper creates a local Git repository with both commits and prints their SHAs:

```sh
uv run python scripts/demo/setup_demo_repos.py --demo demo-order-system
```

Then follow the main scenario (replace `<…>` with the values printed by each command; `bugclone
--help` and the [CLI reference](cli.md) list every option):

```sh
bugclone project create --name demo
bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <bugged-sha> --upload
bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
bugclone case attach <case-id> ./order-service.log --role log
bugclone plan <case-id> --json
```

`--upload` packs the commit with `git archive` on your machine and uploads it as a source snapshot: the
API of the Docker stack runs in a container and cannot read a checkout on your disk (without
`--upload` it answers `POLICY_DENIED`). Lite mode (`just up-lite`) can also read the path directly.

`plan` returns the observations BugClone extracted, the matched API operation and, when the report is
specific enough, a test plan; otherwise it lists the missing inputs. Launching a plan needs your
approval because it starts containers from your source:

```sh
bugclone approval list --case <case-id>
bugclone approval review <approval-id>      # shows what will run, then approve or reject
bugclone run <case-id>
bugclone events <run-id>
```

The event stream shows the stages: provisioning, baseline, dataset search and reduction,
verification in three fresh sandboxes plus a negative control, packaging. Expect a few minutes on
the first run while images are prepared.

```sh
bugclone status <run-id> --json            # "verdict": "VERIFIED_REPRODUCTION"
bugclone report <run-id>
bugclone export <run-id> --output bugclone-demo.bcz
```

`export` asks for a second approval (capsule export) and runs the privacy gate before writing the
file. Without `--wait-approval` it stops and prints the approval to review and the capsule id; after
you approve, download that capsule with `bugclone capsule download <capsule-id> --output
bugclone-demo.bcz`. Running `export` again requests a new capsule and a new approval.

## 5. Replay and verify the fix

```sh
bugclone capsule inspect ./bugclone-demo.bcz      # JSON summary, nothing is executed
bugclone replay ./bugclone-demo.bcz               # exit code 10: defect reproduced
bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <fixed-sha> --upload
bugclone verify-fix ./bugclone-demo.bcz --source <fixed-source-id>   # exit code 0: fix verified
```

`replay` works without the API, without a model provider and without the original data. Exit codes
are listed in the [CLI reference](cli.md#exit-codes).

## 6. Stop and clean up

```sh
just down                  # stops the stack; the data volumes are kept
just down --volumes        # also deletes the database, the artifact store and leftover sandboxes
```

`just down` only removes containers, networks and volumes of your compose project and the sandboxes
labelled with its worker id; other Docker workloads on the host are not touched.

## 7. Your own application

The demos come prepared. For a service of your own, add three things on a branch of your repository
(the [external validation cases](../scripts/external-validation/cases) are complete worked examples on
FastAPI, Go and a stateless Python service):

1. **`bugclone.app.yaml`** in the application directory: the services, their build context or pinned
   image, internal ports, health checks and, for PostgreSQL, the schema file. Secrets are never
   written there: list their names in `env_keys` and the sandbox generates them (`DATABASE_URL` is
   derived from the database service). The schema is
   [`bugclone.app.schema.json`](../packages/adapter-sdk/schemas/bugclone.app.schema.json). The service
   must have a `Dockerfile` and listen on all interfaces inside its container.
2. **A test plan** (`TestPlan` YAML): the oracle (requests, SQL observations, preconditions, the
   triggering action and the expected checks), the reference failure and the trigger predicates the
   dataset engine synthesizes rows for. Variables such as `order_id: 4242` pin the synthesized row to
   the one the oracle reads. Keep `negative_control: {fixture_ref: generated:negative}`: the engine
   builds the same data without the trigger, and it must pass.
3. **A report** (`bugclone case attach ... --role log`) and an `--expected` text that is a checkable
   predicate (for example `status == 200`), so the analysis can propose a plan itself.

```sh
bugclone project create --name my-service
bugclone source add --project my-service --repo . --commit <bugged-sha> --subdir <app-dir> --upload
bugclone case create --project my-service --title "..." --expected "status == 200" --source <source-id>
bugclone plan submit <case-id> --file plan.yaml        # LAUNCH_PLAN approval
bugclone approval review <approval-id>
bugclone run start <case-id> --plan <plan-id> --watch
```

Continue with `export`, `replay` and `verify-fix` as in sections 4 and 5. What this does not cover
yet (for example services without a database) is listed in [Known limitations](known-limitations.md).

## Next steps

* Learn the vocabulary in [Concepts](concepts.md).
* Connect an AI coding agent through [MCP](cli.md#mcp-server).
* Explore an application without a bug report with [Autonomous discovery](discovery.md).
* Deploy for a team with the [Operator guide](operator-guide.md); back up, upgrade and clean up with
  the [operations runbooks](operations/README.md).
