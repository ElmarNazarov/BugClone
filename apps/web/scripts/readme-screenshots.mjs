// SPDX-License-Identifier: Apache-2.0
/**
 * README screenshots (docs/assets/readme): captures pages of the web UI of a RUNNING local stack, and
 * renders real CLI output as a terminal picture. It runs in .github/workflows/readme-screenshots.yml on a
 * GitHub-hosted runner after a §19.8 demo has filled the stack with synthetic data; it is never part of
 * the product.
 *
 * Usage: node scripts/readme-screenshots.mjs --pages pages.json --out DIR [--base-url URL] [--token-file PATH]
 *
 * pages.json is a list of shots:
 *   {"name": "run-verified", "path": "/runs/<id>", "click": "Verification", "waitText": "Verified"}
 *       a web UI page (signed in); "click" opens a tab or link of that name, "waitText" waits for a text
 *   {"name": "cli-demo", "terminal": "demo.log", "title": "$ just demo --yes", "tail": 40}   a text file
 *
 * The token is read from the file and sent only to the web UI's own /api/auth/login; it is never printed.
 * Every shot uses the same 1440x900 light viewport (English, UTC).
 */
import { readFileSync, mkdirSync } from "node:fs";
import { join, resolve } from "node:path";

import { chromium } from "@playwright/test";

const VIEWPORT = { width: 1440, height: 900 };

function args(argv) {
  const out = { baseUrl: "http://127.0.0.1:7461", tokenFile: null, pages: null, out: null };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const value = argv[i + 1];
    if (key === "--base-url") out.baseUrl = value;
    else if (key === "--token-file") out.tokenFile = value;
    else if (key === "--pages") out.pages = value;
    else if (key === "--out") out.out = value;
    else throw new Error(`unknown argument ${key}`);
    i += 1;
  }
  if (!out.pages || !out.out) throw new Error("--pages and --out are required");
  return out;
}

function escapeHtml(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Strip ANSI colour sequences that a CLI may print.
function plain(text) {
  // eslint-disable-next-line no-control-regex
  return text.replace(/\x1b\[[0-9;]*[A-Za-z]/g, "");
}

function terminalHtml(title, body) {
  return `<!doctype html><html><head><meta charset="utf-8"><style>
  body { margin: 0; background: #eef2f7; font-family: ui-sans-serif, system-ui, sans-serif; }
  .frame { margin: 32px auto; width: 1340px; border-radius: 10px; overflow: hidden;
           box-shadow: 0 10px 30px rgba(15, 23, 42, 0.18); background: #0f172a; }
  .bar { display: flex; align-items: center; gap: 8px; padding: 10px 14px; background: #1e293b; }
  .dot { width: 12px; height: 12px; border-radius: 50%; }
  .t { color: #cbd5e1; font-size: 13px; margin-left: 10px; font-family: ui-monospace, monospace; }
  pre { margin: 0; padding: 18px 22px; color: #e2e8f0; font: 13.5px/1.5 "DejaVu Sans Mono", ui-monospace, monospace;
        white-space: pre-wrap; word-break: break-word; }
  </style></head><body><div class="frame"><div class="bar">
  <span class="dot" style="background:#ef4444"></span><span class="dot" style="background:#f59e0b"></span>
  <span class="dot" style="background:#22c55e"></span><span class="t">${escapeHtml(title)}</span></div>
  <pre>${escapeHtml(body)}</pre></div></body></html>`;
}

async function main() {
  const opts = args(process.argv.slice(2));
  const shots = JSON.parse(readFileSync(opts.pages, "utf8"));
  mkdirSync(opts.out, { recursive: true });
  const browser = await chromium.launch();
  const context = await browser.newContext({
    viewport: VIEWPORT,
    deviceScaleFactor: 1,
    locale: "en-US",
    timezoneId: "UTC",
    colorScheme: "light",
  });
  if (shots.some((s) => s.path)) {
    if (!opts.tokenFile) throw new Error("--token-file is required for web UI shots");
    const token = readFileSync(opts.tokenFile, "utf8").trim();
    // The login route accepts only same-origin mutations (CSRF guard), so send the web UI's own Origin.
    const response = await context.request.post(`${opts.baseUrl}/api/auth/login`, {
      data: { token },
      headers: { origin: new URL(opts.baseUrl).origin },
    });
    if (!response.ok()) throw new Error(`sign-in to the web UI failed with HTTP ${response.status()}`);
  }
  const page = await context.newPage();
  let failed = 0;
  for (const shot of shots) {
    const file = join(opts.out, `${shot.name}.png`);
    try {
      if (shot.terminal) {
        const lines = plain(readFileSync(resolve(shot.terminal), "utf8")).replace(/\s+$/, "").split("\n");
        const body = (shot.tail ? lines.slice(-shot.tail) : lines).join("\n");
        await page.setContent(terminalHtml(shot.title ?? shot.terminal, body));
        await page.locator(".frame").screenshot({ path: file });
      } else {
        await page.goto(`${opts.baseUrl}${shot.path}`, { waitUntil: "networkidle", timeout: 60_000 });
        if (shot.click) {
          const name = { name: shot.click, exact: true };
          await page.getByRole("tab", name).or(page.getByRole("link", name)).first().click();
          await page.waitForLoadState("networkidle");
        }
        if (shot.waitText) await page.getByText(shot.waitText, { exact: false }).first().waitFor({ timeout: 30_000 });
        if (shot.scrollTo) await page.getByText(shot.scrollTo, { exact: false }).first().scrollIntoViewIfNeeded();
        await page.waitForTimeout(800);
        if (new URL(page.url()).pathname.startsWith("/login")) throw new Error("redirected to the sign-in page");
        await page.screenshot({ path: file, fullPage: false });
      }
      console.log(`ok    ${shot.name}`);
    } catch (error) {
      failed += 1;
      console.log(`FAIL  ${shot.name}: ${error instanceof Error ? error.message.split("\n")[0] : String(error)}`);
      await page.screenshot({ path: join(opts.out, `${shot.name}.failed.png`) }).catch(() => undefined);
    }
  }
  await browser.close();
  if (failed > 0) process.exitCode = 1;
}

await main();
