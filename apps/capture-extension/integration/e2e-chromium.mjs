// SPDX-License-Identifier: Apache-2.0
/**
 * Real-browser end-to-end check of the built Chromium extension (run inside the
 * bugclone/browser-runner image, which ships playwright-core and Chrome for Testing):
 *
 *   node e2e-chromium.mjs <extension-dir> <out-dir>
 *
 * 1. serves a small app on 127.0.0.1 (ephemeral port) with a form, a failing API call, a
 *    console error and PII in the page;
 * 2. loads the unpacked extension; because headless automation can neither answer the browser's
 *    permission prompt nor click the toolbar button (which grants activeTab for screenshots), the
 *    caller passes a copy of dist/chromium whose manifest additionally declares
 *    `host_permissions: ["<all_urls>"]` - all code is the shipped build, and the recorder's own
 *    origin allowlist is what this test verifies;
 * 3. drives the real background/content/hook code through the extension's own message API and
 *    real (trusted) Playwright input, then exports through the preview page's Download buttons;
 * 4. writes the downloaded files plus a JSON report to <out-dir> for the Python test to verify
 *    against the domain EvidenceBundle model.
 */
import { createServer } from "node:http";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright-core";

const [extDir, outDir] = process.argv.slice(2);
if (!extDir || !outDir) {
  console.error("usage: node e2e-chromium.mjs <extension-dir> <out-dir>");
  process.exit(64);
}
mkdirSync(outDir, { recursive: true });

const PAGE = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Orders</title></head><body>
<h1>Order 4242</h1>
<p>Customer: alice.customer@example.com, account 99887766</p>
<form id="f" onsubmit="event.preventDefault(); save();">
  <label for="name">Full name</label><input id="name" name="fullname" type="text">
  <label for="pw">Password</label><input id="pw" name="password" type="password">
  <button type="submit" data-testid="save-order">Save order</button>
</form>
<p id="status"></p>
<script>
function save() {
  fetch('/api/orders/4242?token=SECRET_TOKEN_123&view=full', { method: 'POST' })
    .then(r => { document.getElementById('status').textContent = 'HTTP ' + r.status; });
  console.error('save failed for alice.customer@example.com with password=hunter2');
}
</script></body></html>`;

const server = createServer((req, res) => {
  if (req.method === "POST" && req.url?.startsWith("/api/orders/")) {
    res.writeHead(500, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: "SAVE_FAILED", email: "alice.customer@example.com" }));
    return;
  }
  res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
  res.end(PAGE);
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const appUrl = `http://127.0.0.1:${server.address().port}/orders/4242?session=SESSION_SECRET&tab=items`;

const report = { steps: [], errors: [] };
const step = (name, value) => report.steps.push({ name, value });

const ctx = await chromium.launchPersistentContext(join("/tmp", `bc-ext-profile-${process.pid}`), {
  channel: "chromium",
  headless: true,
  acceptDownloads: true,
  viewport: { width: 1000, height: 700 },
  args: [`--disable-extensions-except=${extDir}`, `--load-extension=${extDir}`, "--disable-dev-shm-usage", "--disable-gpu"],
});
try {
  let [sw] = ctx.serviceWorkers();
  if (!sw) sw = await ctx.waitForEvent("serviceworker", { timeout: 20_000 });
  const extId = new URL(sw.url()).host;

  const app = await ctx.newPage();
  await app.goto(appUrl);

  // an extension page acts as the "popup": it talks to the background like the real popup does
  const ui = await ctx.newPage();
  await ui.goto(`chrome-extension://${extId}/options.html`);
  const send = (msg) => ui.evaluate((m) => chrome.runtime.sendMessage(m), msg);
  const appTab = await ui.evaluate(async (url) => {
    const [t] = await chrome.tabs.query({ url: url.replace(/\?.*$/, "*") });
    return { id: t.id, windowId: t.windowId };
  }, appUrl);

  const started = await send({ type: "session/start", tab_id: appTab.id, window_id: appTab.windowId, url: appUrl });
  step("start", { ok: started.ok, error: started.error ?? null, state: started.session?.state ?? null });

  await app.bringToFront();
  await app.waitForTimeout(300);
  // trusted user input through the real browser input pipeline
  await app.fill("#name", "Alice Customer");
  await app.fill("#pw", "hunter2");
  await app.click("[data-testid=save-order]");
  await app.waitForSelector("#status:has-text('HTTP 500')");
  await app.waitForTimeout(1500); // input debounce + content batching

  // screenshot: sent from the extension page while the app tab is the visible tab
  await ui.evaluate(
    (t) => {
      globalThis.__shot = null;
      setTimeout(() => {
        chrome.runtime
          .sendMessage({ type: "session/screenshot", tab_id: t.id, window_id: t.windowId })
          .then((r) => (globalThis.__shot = r));
      }, 200);
    },
    appTab,
  );
  await app.bringToFront();
  await app.waitForTimeout(2000);
  const shot = await ui.evaluate(() => globalThis.__shot);
  step("screenshot", { ok: shot?.ok ?? false, error: shot?.error ?? null });
  if (shot?.ok) {
    // verify automatic masking on the real image: input fields black, page background untouched
    const art = shot.session.artifacts.find((a) => a.kind === "screenshot");
    const nameBox = await app.locator("#name").boundingBox();
    const pwBox = await app.locator("#pw").boundingBox();
    const points = {
      name_field: [nameBox.x + nameBox.width / 2, nameBox.y + nameBox.height / 2],
      password_field: [pwBox.x + pwBox.width / 2, pwBox.y + pwBox.height / 2],
      background: [990, 690],
    };
    const pixels = await ui.evaluate(
      async ({ b64, pts }) => {
        const bmp = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], { type: "image/png" }));
        const canvas = new OffscreenCanvas(bmp.width, bmp.height);
        const g = canvas.getContext("2d");
        g.drawImage(bmp, 0, 0);
        const out = { width: bmp.width, height: bmp.height };
        for (const [k, [x, y]] of Object.entries(pts)) out[k] = Array.from(g.getImageData(Math.round(x), Math.round(y), 1, 1).data);
        return out;
      },
      { b64: art.data_base64, pts: points },
    );
    step("screenshot_pixels", { ...pixels, notes: art.notes });
  }

  const dom = await send({ type: "session/dom-snapshot", tab_id: appTab.id });
  step("dom_snapshot", { ok: dom.ok, error: dom.error ?? null });
  const marker = await send({ type: "session/marker", tab_id: appTab.id });
  step("marker", { ok: marker.ok });

  // navigation away from the allowlisted origin must not be recorded
  await app.goto("about:blank");
  await app.waitForTimeout(500);

  const stopped = await send({ type: "session/stop", tab_id: appTab.id });
  step("stop", { ok: stopped.ok, state: stopped.session?.state ?? null });
  const live = await send({ type: "session/get", tab_id: appTab.id });
  writeFileSync(join(outDir, "session-summary.json"), JSON.stringify({
    events: live.session.events.length,
    network: live.session.network.length,
    console: live.session.console.length,
    artifacts: live.session.artifacts.map((a) => ({ kind: a.kind, notes: a.notes })),
    redactions: live.session.redactions,
    dropped: live.session.dropped,
  }, null, 2));

  // review & export through the preview page buttons
  const preview = await ctx.newPage();
  const pageErrors = [];
  preview.on("pageerror", (e) => pageErrors.push(String(e)));
  await preview.goto(`chrome-extension://${extId}/preview.html?tab=${appTab.id}`);
  await preview.waitForSelector("#content:not(.hidden)");
  const iframeCsp = await preview.locator(".artifact iframe").first().getAttribute("sandbox");
  step("preview_iframe_sandbox", iframeCsp);
  for (const [button, file] of [["#download-json", "bundle.json"], ["#download-zip", "bundle.zip"]]) {
    const [download] = await Promise.all([preview.waitForEvent("download"), preview.click(button)]);
    await download.saveAs(join(outDir, file));
    step(`download:${file}`, download.suggestedFilename());
  }
  step("preview_status", await preview.locator("#status").innerText());
  step("preview_page_errors", pageErrors);

  // discard clears the in-memory buffer
  const discarded = await send({ type: "session/discard", tab_id: appTab.id });
  const after = await send({ type: "session/get", tab_id: appTab.id });
  step("discard", { ok: discarded.ok, remaining: after.session ?? null });
} catch (e) {
  report.errors.push(String(e?.stack ?? e));
} finally {
  await ctx.close().catch(() => undefined);
  server.close();
  writeFileSync(join(outDir, "report.json"), JSON.stringify(report, null, 2));
}
process.exit(report.errors.length ? 1 : 0);
