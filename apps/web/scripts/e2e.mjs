#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// End-to-end runner for the web UI (T-26, NFR-27): builds the app, starts the standalone server
// on an ephemeral 127.0.0.1 port, starts the pinned Playwright browser server in Docker
// (mcr.microsoft.com/playwright:v<@playwright/test version>-noble, container name `bctest-web-e2e-*`),
// runs `playwright test` against it and always removes the container and the server.
//
// Usage: node scripts/e2e.mjs [playwright test args...]
// Environment:
//   E2E_SKIP_BUILD=1            reuse the existing .next build
//   E2E_DOCKER_NETWORK=bridge   (default on Windows/macOS: Docker Desktop, browser reaches the host
//                               through host.docker.internal) | host (default on Linux)
//   BUGCLONE_PLAYWRIGHT_IMAGE   override the image (must match the installed Playwright version)
//
// Without Docker it prints BLOCKED with the remediation and exits with code 2; it never reports
// success for tests that did not run.
import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { cpSync, createWriteStream, existsSync, mkdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { connect, createServer } from "node:net";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const requireFromWeb = createRequire(join(webRoot, "package.json"));
const BLOCKED_EXIT = 2;
const CONTAINER_PORT = 3000;

function log(message) {
  process.stdout.write(`[e2e] ${message}\n`);
}

function blocked(reason, remediation) {
  process.stderr.write(`[e2e] BLOCKED: ${reason}\n[e2e] Remediation: ${remediation}\n`);
  process.exit(BLOCKED_EXIT);
}

function run(command, args, options = {}) {
  return spawnSync(command, args, { encoding: "utf8", shell: false, ...options });
}

function packageDir(fromRequire, name) {
  return dirname(fromRequire.resolve(`${name}/package.json`));
}

function freePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolvePort(port));
    });
  });
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function waitForHttp(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let last = "no response";
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { redirect: "manual" });
      if (response.status < 500) return;
      last = `HTTP ${response.status}`;
    } catch (error) {
      last = error instanceof Error ? error.message : String(error);
    }
    await sleep(250);
  }
  throw new Error(`${url} did not answer within ${timeoutMs} ms (${last})`);
}

async function waitForTcp(port, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await new Promise((r) => {
      const socket = connect({ host: "127.0.0.1", port }, () => {
        socket.end();
        r(true);
      });
      socket.on("error", () => r(false));
    });
    if (ok) return;
    await sleep(250);
  }
  throw new Error(`browser server on 127.0.0.1:${port} did not start within ${timeoutMs} ms`);
}

// ------------------------------------------------------------------ preconditions
const playwrightTestDir = packageDir(requireFromWeb, "@playwright/test");
const requireFromTest = createRequire(join(playwrightTestDir, "package.json"));
const playwrightDir = packageDir(requireFromTest, "playwright");
const playwrightCoreDir = packageDir(createRequire(join(playwrightDir, "package.json")), "playwright-core");
const version = requireFromWeb("@playwright/test/package.json").version;
const coreVersion = createRequire(join(playwrightCoreDir, "package.json"))("./package.json").version;
if (coreVersion !== version) {
  blocked(`playwright-core ${coreVersion} does not match @playwright/test ${version}`, "run `pnpm install` so the Playwright packages agree");
}
const image = process.env.BUGCLONE_PLAYWRIGHT_IMAGE ?? `mcr.microsoft.com/playwright:v${version}-noble`;

const docker = run("docker", ["version", "--format", "{{.Server.Version}}"]);
if (docker.error || docker.status !== 0) {
  blocked(
    `Docker is not available (${docker.error ? docker.error.message : (docker.stderr || "").trim() || `exit ${docker.status}`})`,
    `install and start Docker (Docker Desktop on Windows/macOS), then run \`pnpm --filter @bugclone/web test:e2e\`; the browsers run in ${image}`,
  );
}
log(`Docker ${docker.stdout.trim()}; browser image ${image}`);

const network = process.env.E2E_DOCKER_NETWORK ?? (process.platform === "linux" ? "host" : "bridge");
if (network !== "host" && network !== "bridge") blocked(`E2E_DOCKER_NETWORK=${network} is not supported`, "use `host` or `bridge`");

// ------------------------------------------------------------------ build
if (process.env.E2E_SKIP_BUILD !== "1") {
  log("building the app (next build)");
  const nextBin = requireFromWeb.resolve("next/dist/bin/next");
  const build = spawnSync(process.execPath, [nextBin, "build"], { cwd: webRoot, stdio: "inherit", env: { ...process.env, NEXT_TELEMETRY_DISABLED: "1" } });
  if (build.status !== 0) process.exit(build.status ?? 1);
}
const standaloneDir = join(webRoot, ".next", "standalone", "apps", "web");
const serverJs = join(standaloneDir, "server.js");
if (!existsSync(serverJs)) blocked(`no standalone build at ${serverJs}`, "run `pnpm --filter @bugclone/web build` (output: standalone) or unset E2E_SKIP_BUILD");
// The standalone bundle serves static assets only when they are copied next to it (as the image does).
rmSync(join(standaloneDir, ".next", "static"), { recursive: true, force: true });
mkdirSync(join(standaloneDir, ".next"), { recursive: true });
cpSync(join(webRoot, ".next", "static"), join(standaloneDir, ".next", "static"), { recursive: true });
if (existsSync(join(webRoot, "public"))) cpSync(join(webRoot, "public"), join(standaloneDir, "public"), { recursive: true });

// ------------------------------------------------------------------ run
const containerName = `bctest-web-e2e-${randomBytes(4).toString("hex")}`;
let server = null;
let containerStarted = false;
let exitCode = 1;

function cleanup() {
  if (containerStarted) {
    run("docker", ["rm", "-f", containerName]);
    containerStarted = false;
    log(`removed container ${containerName}`);
  }
  if (server && server.exitCode === null) {
    server.kill();
    server = null;
    log("stopped the web server");
  }
}

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    cleanup();
    process.exit(130);
  });
}

try {
  const webPort = await freePort();
  // Synthetic upstream for browser downloads, started by Playwright's global setup (e2e/upstream.ts).
  const upstreamPort = await freePort();
  server = spawn(process.execPath, [serverJs], {
    cwd: standaloneDir,
    stdio: ["ignore", "pipe", "pipe"],
    env: {
      PATH: process.env.PATH ?? "",
      SYSTEMROOT: process.env.SYSTEMROOT ?? "",
      NODE_ENV: "production",
      PORT: String(webPort),
      HOSTNAME: "127.0.0.1",
      NEXT_TELEMETRY_DISABLED: "1",
      // In-page calls are intercepted in the browser; only downloads reach this synthetic upstream,
      // which answers 404 (and fails the run) for anything else.
      BUGCLONE_API_URL: `http://127.0.0.1:${upstreamPort}`,
    },
  });
  mkdirSync(join(webRoot, "e2e-results"), { recursive: true });
  const serverLog = createWriteStream(join(webRoot, "e2e-results", "web-server.log"));
  server.stdout.pipe(serverLog);
  server.stderr.on("data", (chunk) => {
    serverLog.write(chunk);
    process.stderr.write(`[web] ${chunk}`);
  });
  await waitForHttp(`http://127.0.0.1:${webPort}/login`, 30_000);
  log(`web server on 127.0.0.1:${webPort}`);

  const wsHostPort = network === "host" ? await freePort() : null;
  const dockerArgs = [
    "run",
    "-d",
    "--rm",
    "--init",
    "--name",
    containerName,
    "--label",
    "bugclone.test=web-e2e",
    "--user",
    "pwuser",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--shm-size",
    "1g",
    "-v",
    `${playwrightCoreDir}:/opt/playwright-core:ro`,
    ...(network === "host" ? ["--network", "host"] : ["-p", `127.0.0.1::${CONTAINER_PORT}`]),
    image,
    "node",
    "/opt/playwright-core/cli.js",
    "run-server",
    "--port",
    String(wsHostPort ?? CONTAINER_PORT),
    "--host",
    network === "host" ? "127.0.0.1" : "0.0.0.0",
  ];
  const started = run("docker", dockerArgs);
  if (started.status !== 0) throw new Error(`docker run failed: ${(started.stderr || "").trim()}`);
  containerStarted = true;
  let wsPort = wsHostPort;
  if (wsPort === null) {
    const mapping = run("docker", ["port", containerName, `${CONTAINER_PORT}/tcp`]);
    const match = /:(\d+)\s*$/m.exec(mapping.stdout ?? "");
    if (mapping.status !== 0 || !match) throw new Error(`cannot read the published port: ${(mapping.stderr || mapping.stdout || "").trim()}`);
    wsPort = Number(match[1]);
  }
  await waitForTcp(wsPort, 60_000);
  log(`browser server ${containerName} on 127.0.0.1:${wsPort}`);

  const baseURL = network === "host" ? `http://127.0.0.1:${webPort}` : `http://host.docker.internal:${webPort}`;
  const cli = join(playwrightTestDir, "cli.js");
  const tests = spawnSync(process.execPath, [cli, "test", "--config", join(webRoot, "playwright.config.ts"), ...process.argv.slice(2)], {
    cwd: webRoot,
    stdio: "inherit",
    env: { ...process.env, E2E_BASE_URL: baseURL, PW_WS_ENDPOINT: `ws://127.0.0.1:${wsPort}/`, E2E_UPSTREAM_PORT: String(upstreamPort) },
  });
  exitCode = tests.status ?? 1;
  if (exitCode !== 0) {
    const logs = run("docker", ["logs", "--tail", "40", containerName]);
    process.stderr.write(`[e2e] browser server log (tail):\n${logs.stdout}${logs.stderr}`);
  }
} catch (error) {
  process.stderr.write(`[e2e] ${error instanceof Error ? error.message : String(error)}\n`);
  exitCode = 1;
} finally {
  cleanup();
}
process.exit(exitCode);
