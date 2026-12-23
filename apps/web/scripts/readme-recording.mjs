// SPDX-License-Identifier: Apache-2.0
/**
 * README hero recording (docs/assets/readme): records the web UI of a RUNNING local stack while a §19.8 demo
 * run progresses to its verdict. It runs in .github/workflows/readme-screenshots.yml on a GitHub-hosted runner
 * next to the demo (synthetic data only); the workflow turns the WebM into a small animated picture with
 * ffmpeg. It is never part of the product.
 *
 * Usage: node scripts/readme-recording.mjs --token-file PATH --out DIR [--base-url URL] [--kind reproduce]
 *        [--wait-text "Verified reproduction"] [--timeout-s 1800]
 *
 * It waits for the first project and its first run of --kind (through the web UI's own API proxy), opens the
 * run page in a recording context and stops a few seconds after the run outcome shows --wait-text. The
 * outcome is read from the page as the product shows it; nothing is decided here. The token is read from the
 * file and sent only to the web UI's own /api/auth/login; it is never printed.
 */
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { chromium } from "@playwright/test";

const VIEWPORT = { width: 1280, height: 800 };

function args(argv) {
  const out = { baseUrl: "http://127.0.0.1:7461", tokenFile: null, out: null, kind: "reproduce", waitText: "Verified reproduction", timeoutS: 1800 };
  for (let i = 0; i < argv.length; i += 2) {
    const [key, value] = [argv[i], argv[i + 1]];
    if (key === "--base-url") out.baseUrl = value;
    else if (key === "--token-file") out.tokenFile = value;
    else if (key === "--out") out.out = value;
    else if (key === "--kind") out.kind = value;
    else if (key === "--wait-text") out.waitText = value;
    else if (key === "--timeout-s") out.timeoutS = Number(value);
    else throw new Error(`unknown argument ${key}`);
  }
  if (!out.tokenFile || !out.out) throw new Error("--token-file and --out are required");
  return out;
}

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

async function signIn(context, baseUrl, tokenFile) {
  const token = readFileSync(tokenFile, "utf8").trim();
  // The login route accepts only same-origin mutations (CSRF guard), so send the web UI's own Origin.
  const response = await context.request.post(`${baseUrl}/api/auth/login`, { data: { token }, headers: { origin: new URL(baseUrl).origin } });
  if (!response.ok()) throw new Error(`sign-in to the web UI failed with HTTP ${response.status()}`);
}

async function items(context, url) {
  const response = await context.request.get(url);
  if (!response.ok()) return [];
  const body = await response.json();
  return Array.isArray(body) ? body : (body.items ?? []);
}

/** The first run of the wanted kind in the first project, as soon as the demo has created it. */
async function waitForRun(context, opts, deadline) {
  const proxy = `${opts.baseUrl}/api/proxy`;
  while (Date.now() < deadline) {
    for (const project of await items(context, `${proxy}/projects`)) {
      const runs = await items(context, `${proxy}/projects/${encodeURIComponent(project.id)}/runs?kind=${encodeURIComponent(opts.kind)}`);
      const first = runs.sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)))[0];
      if (first) return first.id;
    }
    await sleep(2000);
  }
  throw new Error(`no ${opts.kind} run appeared within ${opts.timeoutS} s`);
}

async function main() {
  const opts = args(process.argv.slice(2));
  mkdirSync(opts.out, { recursive: true });
  const deadline = Date.now() + opts.timeoutS * 1000;
  const browser = await chromium.launch();
  const base = { viewport: VIEWPORT, deviceScaleFactor: 1, locale: "en-US", timezoneId: "UTC", colorScheme: "light" };
  const probe = await browser.newContext(base);
  await signIn(probe, opts.baseUrl, opts.tokenFile);
  const runId = await waitForRun(probe, opts, deadline);
  await probe.close();
  console.log(`recording run ${runId}`);

  const context = await browser.newContext({ ...base, recordVideo: { dir: opts.out, size: VIEWPORT } });
  await signIn(context, opts.baseUrl, opts.tokenFile);
  const page = await context.newPage();
  const started = Date.now();
  let outcome = "timeout";
  try {
    await page.goto(`${opts.baseUrl}/runs/${encodeURIComponent(runId)}`, { waitUntil: "networkidle", timeout: 60_000 });
    const verdict = page.getByRole("group", { name: "Run outcome" }).getByText(opts.waitText, { exact: true });
    await verdict.waitFor({ timeout: Math.max(1000, deadline - Date.now()) });
    outcome = "shown";
    await sleep(4000); // keep the final state on screen
  } catch (error) {
    console.log(`FAIL  ${error instanceof Error ? error.message.split("\n")[0] : String(error)}`);
  }
  const video = page.video();
  await context.close();
  await browser.close();
  const path = video ? await video.path() : null;
  if (path) renameSync(path, join(opts.out, "run.webm"));
  writeFileSync(join(opts.out, "recording.json"), JSON.stringify({ run_id: runId, outcome, seconds: Math.round((Date.now() - started) / 1000) }, null, 2) + "\n");
  console.log(`outcome ${outcome}`);
  if (outcome !== "shown" || !path) process.exitCode = 1;
}

await main();
