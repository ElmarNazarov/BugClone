# bugclone/browser-runner image

Container image for `@bugclone/browser-runner` (`packages/browser-runner`). It is based on
`mcr.microsoft.com/playwright:v1.66.1-noble`, whose tag is pinned to the npm `playwright-core`
version so the bundled Chromium (Chrome for Testing), Firefox and WebKit builds match the protocol
the library speaks. Browsers are never installed on the host.

## Build

The build context is the repository root:

```text
docker build -f infrastructure/runner-images/browser-runner/Dockerfile --target runtime -t bugclone/browser-runner:dev .
```

`Dockerfile.dockerignore` limits the context to the runner package sources and `schemas/*.json`.

| Stage | Purpose |
|---|---|
| `base` | Playwright image plus a writable Chrome for Testing managed-policy directory (symlink into `/tmp/pwuser`). |
| `build` | `npm install` (no lockfile, pinned versions), then `tsc` to `dist/`. |
| `test` | Runs the unit suite and the real three-engine suite as `pwuser` (`docker build --target test -t bctest-browser-runner-test:dev .` then `docker run --rm ...`). |
| `runtime` | Production dependencies plus `dist/` only. `USER pwuser` (uid 1001), `HOME=/tmp/pwuser`. Entrypoint: `node dist/cli.js --plan /in/ui-plan.json --out /out/ui-result.json`. |

## Run

```text
docker run --rm \
  --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 512 --memory 3g \
  --network <sandbox-internal-network> \
  -v <plan-dir>:/in:ro -v <out-dir>:/out \
  bugclone/browser-runner:dev [--timeout-ms N]
```

Mounts and requirements:

- `/in/ui-plan.json`: the plan. It can be mounted read-only.
- `/out` must be writable by uid 1001. It receives `ui-result.json` and `artifacts/*.png`.
- `/tmp` must be a writable tmpfs. It holds HOME, browser profiles and the generated Chromium
  HSTS bypass policy. Firefox refuses to start without a writable HOME.
- No added capabilities are needed. Chromium runs without its own sandbox (Playwright default `chromiumSandbox: false`), as is usual in
  containers, so the container boundary (and gVisor where available) is the isolation layer.
- `docker stop` sends SIGTERM. The runner then writes a partial result with
  `cancelled: ...` and exits `2`.

Probe which engines work in a given environment:

```text
docker run --rm --read-only --tmpfs /tmp bugclone/browser-runner:dev --probe
```

## Tests

`uv run pytest packages/browser-runner -m docker` builds this image and checks it end to end. A
static sidecar app runs on an `--internal` network, the runner executes a three-engine plan, a
SIGTERM flush is tested, and a non-root probe is run. The test also builds and runs the `test`
stage. All resources are named `bctest-*` and are removed afterwards.

`uv run pytest apps/capture-extension -m docker` reuses the image to load the BugClone Capture
extension into Chrome for Testing.
