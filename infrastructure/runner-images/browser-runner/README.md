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

`Dockerfile.dockerignore` limits the context to the runner package sources, `schemas/*.json` and
`fonts.conf`.

| Stage | Purpose |
|---|---|
| `base` | Playwright image plus the `bugclone` user (uid/gid 10001), a writable Chrome for Testing managed-policy directory (symlink into `/tmp/bugclone`) and the fixed font profile (`fonts.conf` as `/etc/fonts/conf.d/99-bugclone-fixed-fonts.conf`). The build fails unless fontconfig resolves `sans-serif`, `serif` and `monospace` to Liberation Sans, Serif and Mono. |
| `build` | `npm install` (no lockfile, pinned versions), then `tsc` to `dist/`. |
| `test` | Runs the unit suite and the real three-engine suite as uid 10001 (`docker build --target test -t bctest-browser-runner-test:dev .` then `docker run --rm ...`). |
| `runtime` | Production dependencies plus `dist/` only. `USER 10001:10001` (the runner image's user too), `HOME=/tmp/bugclone`. `/in` is root-owned (read-only for the runner), `/out` and `/out/artifacts` belong to 10001. Entrypoint: `node dist/cli.js --plan /in/ui-plan.json --out /out/ui-result.json`. |

## Run

```text
docker run --rm \
  --user 10001:10001 --read-only --tmpfs /tmp:rw,nosuid,size=512m --shm-size 512m \
  --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 1024 --memory 2g \
  --network <sandbox-internal-network> \
  -v <plan-dir>:/in:ro -v <out-dir>:/out \
  bugclone/browser-runner:dev --plan /in/ui-plan.json --out /out/ui-result.json --timeout-ms N
```

`bugclone_runner.DockerRunner` starts it exactly like this, except that `/in` and `/out` are
anonymous volumes filled and emptied with `docker cp` (no host path is mounted): the plan is copied
in as root-owned `0644` files, the result and screenshots are copied out after the run. Exit code
`0` and `2` both mean that `ui-result.json` was written (`2`: with infrastructure errors).

Mounts and requirements:

- `/in/ui-plan.json`: the plan. It can be mounted read-only.
- `/out` must be writable by uid 10001. It receives `ui-result.json` and `artifacts/*.png`.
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

The probe reports each engine's launched version, the build pinned by Playwright 1.66.1
(`expected_version`, `version_matches`) and `font_profile`. On 2026-12-20 this image reported
Chromium 161.0.8219.4, Firefox 162.0.1 and WebKit 27.2, all matching their pins, with
`font_profile: bugclone-fixed-fonts-v1`.

## Fixed rendering profile (FP-07)

Screenshots from different runs and engines are only comparable under one rendering profile:

- the action's viewport with device scale factor 1;
- locale `en-US`, timezone `UTC`, light colour scheme and reduced motion (the context profile);
- `fonts.conf`. Without it, the base image resolves `sans-serif` to WenQuanYi Zen Hei. With it,
  the generic families resolve to the Liberation fonts, without hinting and with grayscale
  anti-aliasing.

`node dist/cli.js --diff a.png --against b.png [--threshold N] [--max-ratio R] [--diff-out mask.png]`
compares two screenshots. A plan that runs the same action in several engines also gets
`screenshot_diffs` in `ui-result.json`. Both are evidence, never a verdict.

## Tests

`uv run pytest packages/browser-runner -m docker` builds this image and checks it end to end. A
static sidecar app runs on an `--internal` network, the runner executes a three-engine plan, a
SIGTERM flush is tested, and a non-root probe is run. The test also builds and runs the `test`
stage. All resources are named `bctest-*` and are removed afterwards.

`uv run pytest apps/capture-extension -m docker` reuses the image to load the BugClone Capture
extension into Chrome for Testing.
