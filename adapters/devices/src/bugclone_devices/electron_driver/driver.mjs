// SPDX-License-Identifier: Apache-2.0
// BugClone Electron driver (FP-20).
//
// Protocol: one JSON object per line on stdin ({"id", "cmd", ...}); one JSON response per line on stdout
// ({"id", "ok", "result"} or {"id", "ok": false, "error": {"code", "message"}}). The first line written is
// {"event": "ready"}. Diagnostics never go to stdout.
//
// Backends:
//   * playwright - Playwright's `_electron` API, when playwright / playwright-core is resolvable from the
//     application directory (the app owner's dev dependency; nothing is downloaded here);
//   * cdp        - the app is started with --remote-debugging-port=0 and driven over the Chrome DevTools
//     Protocol with Node's global WebSocket (Node >= 22).
//
// No code received over the protocol is ever evaluated: page-side helpers are constant functions defined in
// this file and selectors / text travel as JSON arguments.

import { spawn } from "node:child_process";
import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import readline from "node:readline";
import { pathToFileURL } from "node:url";

const PROTOCOL = 1;
const MAX_LOG_LINES = 5000;
const logs = [];

function pushLog(source, chunk) {
  for (const line of String(chunk).split(/\r?\n/)) {
    if (!line) continue;
    logs.push(`[${source}] ${line.slice(0, 2000)}`);
    if (logs.length > MAX_LOG_LINES) logs.shift();
  }
}

function send(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class DriverError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

// ------------------------------------------------------------------------------------------- page helpers
const FIND_SRC = String.raw`
  const textOf = (e) => String(e.innerText ?? e.textContent ?? "").trim();
  let els = sel.css ? Array.from(document.querySelectorAll(sel.css)) : Array.from(document.querySelectorAll("body, body *"));
  const narrow = (pred) => (sel.css ? els.filter(pred) : els.filter((e) => pred(e) && !Array.from(e.children).some((c) => pred(c))));
  if (sel.text != null) els = narrow((e) => textOf(e) === sel.text);
  if (sel.text_contains != null) els = narrow((e) => textOf(e).includes(sel.text_contains));
  const el = els[sel.index || 0] || null;
`;

const FN_QUERY = `function (sel, scroll) {
  ${FIND_SRC}
  if (!el) return { found: false, visible: false };
  if (scroll) el.scrollIntoView({ block: "center", inline: "center" });
  const r = el.getBoundingClientRect();
  const st = getComputedStyle(el);
  const visible = r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none" && Number(st.opacity) > 0;
  const isField = (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") && typeof el.value === "string";
  const text = (isField ? el.value : textOf(el)).slice(0, 2000);
  return { found: true, visible, x: r.left + r.width / 2, y: r.top + r.height / 2, text, disabled: !!el.disabled };
}`;

const FN_FOCUS = `function (sel) {
  ${FIND_SRC}
  if (!el) return false;
  el.scrollIntoView({ block: "center" });
  el.focus();
  if (typeof el.select === "function") el.select();
  else if (el.isContentEditable) {
    const range = document.createRange();
    range.selectNodeContents(el);
    const s = getSelection();
    s.removeAllRanges();
    s.addRange(range);
  }
  return document.activeElement === el || el.contains(document.activeElement);
}`;

function textOfElement(el) {
  const isField = (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") && typeof el.value === "string";
  return String(isField ? el.value : (el.innerText ?? el.textContent ?? "")).trim().slice(0, 2000);
}

const KEYS = {
  Enter: [13, "Enter", "\r"],
  Tab: [9, "Tab"],
  Escape: [27, "Escape"],
  Backspace: [8, "Backspace"],
  Delete: [46, "Delete"],
  ArrowUp: [38, "ArrowUp"],
  ArrowDown: [40, "ArrowDown"],
  ArrowLeft: [37, "ArrowLeft"],
  ArrowRight: [39, "ArrowRight"],
  Home: [36, "Home"],
  End: [35, "End"],
  PageUp: [33, "PageUp"],
  PageDown: [34, "PageDown"],
  Space: [32, "Space", " "],
};

// ------------------------------------------------------------------------------------------------ CDP
class Cdp {
  constructor(url) {
    this.url = url;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = [];
    this.closed = false;
  }

  async connect(timeoutMs) {
    if (typeof WebSocket !== "function") {
      throw new DriverError("node_too_old", "CDP mode needs Node.js >= 22 (global WebSocket)");
    }
    this.ws = new WebSocket(this.url);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new DriverError("cdp_connect_timeout", "DevTools connection timed out")), timeoutMs);
      this.ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve();
      });
      this.ws.addEventListener("error", () => {
        clearTimeout(timer);
        reject(new DriverError("cdp_connect_failed", "DevTools websocket error"));
      });
    });
    this.ws.addEventListener("message", (ev) => {
      let msg;
      try {
        msg = JSON.parse(typeof ev.data === "string" ? ev.data : Buffer.from(ev.data).toString("utf8"));
      } catch {
        return;
      }
      if (msg.id && this.pending.has(msg.id)) {
        const waiter = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) waiter.reject(new DriverError("cdp_error", String(msg.error.message || "protocol error")));
        else waiter.resolve(msg.result);
      } else if (msg.method) {
        for (const listener of this.listeners) listener(msg);
      }
    });
    this.ws.addEventListener("close", () => {
      this.closed = true;
      for (const waiter of this.pending.values()) waiter.reject(new DriverError("target_closed", "DevTools connection closed"));
      this.pending.clear();
    });
  }

  send(method, params = {}, timeoutMs = 30000) {
    if (this.closed) return Promise.reject(new DriverError("target_closed", "DevTools connection closed"));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new DriverError("cdp_timeout", `${method} timed out`));
      }, timeoutMs);
      this.pending.set(id, {
        resolve: (v) => {
          clearTimeout(timer);
          resolve(v);
        },
        reject: (e) => {
          clearTimeout(timer);
          reject(e);
        },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  close() {
    try {
      this.ws?.close();
    } catch {
      // already closed
    }
  }
}

function waitExit(child, timeoutMs) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), timeoutMs);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve(true);
    });
  });
}

class CdpBackend {
  mode = "cdp";

  async launch(opts) {
    const args = [
      ...(opts.switches || []),
      "--remote-debugging-port=0",
      "--remote-debugging-address=127.0.0.1",
      `--user-data-dir=${opts.userDataDir}`,
      ...(opts.args || []),
    ];
    this.child = spawn(opts.executable, args, {
      cwd: opts.cwd || undefined,
      env: { ...process.env, ...(opts.env || {}) },
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
    this.child.stdout.on("data", (d) => pushLog("main", d));
    const timeoutMs = opts.timeoutMs || 30000;
    const wsUrl = await new Promise((resolve, reject) => {
      let buffer = "";
      const timer = setTimeout(() => reject(new DriverError("launch_timeout", "the application announced no DevTools endpoint")), timeoutMs);
      this.child.stderr.on("data", (d) => {
        const s = d.toString("utf8");
        pushLog("main", s);
        buffer = (buffer + s).slice(-8192);
        const m = buffer.match(/DevTools listening on (ws:\/\/\S+)/);
        if (m) {
          clearTimeout(timer);
          resolve(m[1]);
        }
      });
      this.child.once("exit", (code) => {
        clearTimeout(timer);
        reject(new DriverError("app_exited", `the application exited with code ${code}`));
      });
      this.child.once("error", (e) => {
        clearTimeout(timer);
        reject(new DriverError("spawn_failed", String(e.code || "spawn error")));
      });
    });
    this.browserWs = wsUrl;
    const origin = `http://${new URL(wsUrl).host}`;
    const deadline = Date.now() + timeoutMs;
    let target = null;
    while (!target && Date.now() < deadline) {
      const res = await fetch(`${origin}/json/list`).catch(() => null);
      const list = res ? await res.json().catch(() => []) : [];
      target = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl) || null;
      if (!target) await sleep(200);
    }
    if (!target) throw new DriverError("no_window", "the application opened no window");
    this.page = new Cdp(target.webSocketDebuggerUrl);
    await this.page.connect(10000);
    this.page.listeners.push((msg) => {
      if (msg.method === "Runtime.consoleAPICalled") {
        const text = (msg.params.args || []).map((a) => (a.value !== undefined ? String(a.value) : a.description || "")).join(" ");
        pushLog("console", `${msg.params.type}: ${text}`);
      } else if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails || {};
        pushLog("exception", String((d.exception && d.exception.description) || d.text || "exception").split("\n")[0]);
      }
    });
    await this.page.send("Page.enable");
    await this.page.send("Runtime.enable");
    if (opts.viewport) {
      const [width, height] = opts.viewport;
      await this.page.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
    }
    await this.waitReady(timeoutMs);
  }

  pid() {
    return this.child ? this.child.pid : null;
  }

  running() {
    return !!this.child && this.child.exitCode === null && this.child.signalCode === null && !this.page?.closed;
  }

  async evalConstant(expression) {
    const res = await this.page.send("Runtime.evaluate", { expression, returnByValue: true });
    return res.result ? res.result.value : undefined;
  }

  async waitReady(timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if ((await this.evalConstant("document.readyState").catch(() => null)) === "complete") return;
      await sleep(100);
    }
    throw new DriverError("load_timeout", "the window did not finish loading");
  }

  async call(fn, args) {
    const doc = await this.page.send("Runtime.evaluate", { expression: "document", returnByValue: false });
    const res = await this.page.send("Runtime.callFunctionOn", {
      functionDeclaration: fn,
      objectId: doc.result.objectId,
      arguments: args.map((value) => ({ value })),
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      const desc = String((res.exceptionDetails.exception && res.exceptionDetails.exception.description) || "");
      if (desc.startsWith("SyntaxError")) throw new DriverError("invalid_selector", "the CSS selector is not valid");
      throw new DriverError("page_error", "a page-side helper failed");
    }
    return res.result.value;
  }

  async query(sel, timeoutMs, wantVisible, scroll = false) {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      const q = await this.call(FN_QUERY, [sel, scroll]);
      if (q.found && (!wantVisible || q.visible)) return q;
      if (Date.now() >= deadline) return q;
      await sleep(100);
    }
  }

  async click(sel, timeoutMs) {
    const q = await this.query(sel, timeoutMs, true, true);
    if (!q.found) throw new DriverError("element_not_found", "no element matches the selector");
    if (!q.visible) throw new DriverError("element_not_visible", "the element is not visible");
    if (q.disabled) throw new DriverError("element_disabled", "the element is disabled");
    for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) {
      await this.page.send("Input.dispatchMouseEvent", { type, x: q.x, y: q.y, button: "left", clickCount: 1 });
    }
  }

  async fill(sel, text, timeoutMs) {
    const q = await this.query(sel, timeoutMs, true, true);
    if (!q.found) throw new DriverError("element_not_found", "no element matches the selector");
    if (!(await this.call(FN_FOCUS, [sel]))) throw new DriverError("not_focusable", "the element could not be focused");
    if (text === "") await this.press("Delete");
    else await this.page.send("Input.insertText", { text });
  }

  async type(text) {
    await this.page.send("Input.insertText", { text });
  }

  async press(name) {
    const k = KEYS[name];
    if (!k) {
      if ([...name].length === 1) return this.page.send("Input.insertText", { text: name });
      throw new DriverError("invalid_key", "unknown key name");
    }
    const [vk, code, text] = k;
    const key = name === "Space" ? " " : name;
    const common = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
    await this.page.send("Input.dispatchKeyEvent", { type: text ? "keyDown" : "rawKeyDown", text, ...common });
    await this.page.send("Input.dispatchKeyEvent", { type: "keyUp", ...common });
  }

  async screenshot(file) {
    const res = await this.page.send("Page.captureScreenshot", { format: "png" });
    await mkdir(path.dirname(file), { recursive: true });
    await writeFile(file, Buffer.from(res.data, "base64"));
  }

  async url() {
    return String(await this.evalConstant("location.href"));
  }

  async navigate(url, timeoutMs) {
    const res = await this.page.send("Page.navigate", { url });
    if (res.errorText) throw new DriverError("navigation_failed", res.errorText);
    await sleep(50);
    await this.waitReady(timeoutMs);
  }

  async close() {
    if (this.browserWs) {
      try {
        const browser = new Cdp(this.browserWs);
        await browser.connect(3000);
        await browser.send("Browser.close", {}, 3000).catch(() => {});
        browser.close();
      } catch {
        // fall through to kill
      }
    }
    this.page?.close();
    if (!(await waitExit(this.child, 5000))) {
      this.child.kill("SIGKILL");
      await waitExit(this.child, 5000);
    }
  }
}

// ------------------------------------------------------------------------------------------ Playwright
class PlaywrightBackend {
  mode = "playwright";

  constructor(pw) {
    this.pw = pw;
  }

  async launch(opts) {
    const timeout = opts.timeoutMs || 30000;
    this.app = await this.pw._electron.launch({
      executablePath: opts.executable,
      args: [...(opts.switches || []), `--user-data-dir=${opts.userDataDir}`, ...(opts.args || [])],
      cwd: opts.cwd || undefined,
      env: { ...process.env, ...(opts.env || {}) },
      timeout,
    });
    const proc = this.app.process();
    proc.stdout?.on("data", (d) => pushLog("main", d));
    proc.stderr?.on("data", (d) => pushLog("main", d));
    this.page = await this.app.firstWindow({ timeout });
    this.page.on("console", (m) => pushLog("console", `${m.type()}: ${m.text()}`));
    this.page.on("pageerror", (e) => pushLog("exception", String(e.message).split("\n")[0]));
    if (opts.viewport) await this.page.setViewportSize({ width: opts.viewport[0], height: opts.viewport[1] });
    await this.page.waitForLoadState("load", { timeout });
  }

  pid() {
    return this.app ? this.app.process().pid : null;
  }

  running() {
    return !!this.page && !this.page.isClosed();
  }

  locator(sel) {
    let loc = sel.css ? this.page.locator(sel.css) : null;
    if (sel.text != null) loc = loc ? loc.filter({ hasText: sel.text }) : this.page.getByText(sel.text, { exact: true });
    if (sel.text_contains != null) loc = loc ? loc.filter({ hasText: sel.text_contains }) : this.page.getByText(sel.text_contains);
    return loc.nth(sel.index || 0);
  }

  async query(sel, timeoutMs, wantVisible) {
    const loc = this.locator(sel);
    try {
      await loc.waitFor({ state: wantVisible ? "visible" : "attached", timeout: Math.max(timeoutMs, 1) });
    } catch {
      return { found: (await loc.count()) > 0, visible: false };
    }
    return { found: true, visible: await loc.isVisible(), text: await loc.evaluate(textOfElement), disabled: await loc.isDisabled().catch(() => false) };
  }

  async click(sel, timeoutMs) {
    await this.locator(sel).click({ timeout: timeoutMs });
  }

  async fill(sel, text, timeoutMs) {
    await this.locator(sel).fill(text, { timeout: timeoutMs });
  }

  async type(text) {
    await this.page.keyboard.insertText(text);
  }

  async press(name) {
    if (!KEYS[name] && [...name].length !== 1) throw new DriverError("invalid_key", "unknown key name");
    await this.page.keyboard.press(name === "Space" ? " " : name);
  }

  async screenshot(file) {
    await mkdir(path.dirname(file), { recursive: true });
    await this.page.screenshot({ path: file });
  }

  async url() {
    return this.page.url();
  }

  async navigate(url, timeoutMs) {
    await this.page.goto(url, { timeout: timeoutMs });
  }

  async close() {
    await this.app.close().catch(() => {});
  }
}

function resolvePlaywright(fromDir, explicit) {
  const req = createRequire(path.join(fromDir, "package.json"));
  for (const name of explicit ? [explicit] : ["playwright", "playwright-core", "@playwright/test"]) {
    try {
      return req.resolve(name);
    } catch {
      // try the next candidate
    }
  }
  return null;
}

// ---------------------------------------------------------------------------------------------- loop
let backend = null;

function need() {
  if (!backend) throw new DriverError("not_launched", "the application is not running");
  return backend;
}

async function handle(req) {
  const timeoutMs = Number.isFinite(req.timeoutMs) ? req.timeoutMs : 10000;
  switch (req.cmd) {
    case "launch": {
      if (backend) await backend.close().catch(() => {});
      backend = null;
      const mode = req.mode || "auto";
      let resolved = null;
      if (mode !== "cdp") {
        resolved = resolvePlaywright(req.cwd || process.cwd(), req.playwright);
        if (!resolved && mode === "playwright") {
          throw new DriverError("playwright_missing", "playwright is not resolvable from the application directory");
        }
      }
      if (resolved) {
        const mod = await import(pathToFileURL(resolved).href);
        const pw = mod._electron ? mod : mod.default;
        if (!pw || !pw._electron) throw new DriverError("playwright_missing", "the resolved playwright has no _electron API");
        backend = new PlaywrightBackend(pw);
      } else {
        backend = new CdpBackend();
      }
      await mkdir(req.userDataDir, { recursive: true });
      try {
        await backend.launch(req);
      } catch (e) {
        await backend.close().catch(() => {});
        backend = null;
        throw e;
      }
      return { mode: backend.mode, url: await backend.url(), pid: backend.pid() };
    }
    case "ping":
      return { running: !!backend && backend.running(), mode: backend ? backend.mode : null };
    case "click":
      await need().click(req.selector, timeoutMs);
      return {};
    case "fill":
      await need().fill(req.selector, String(req.text ?? ""), timeoutMs);
      return {};
    case "type":
      await need().type(String(req.text ?? ""));
      return {};
    case "press":
      await need().press(String(req.key || ""));
      return {};
    case "query": {
      const q = await need().query(req.selector, timeoutMs, !!req.visible);
      return { found: !!q.found, visible: !!q.visible, text: q.text ?? null, disabled: !!q.disabled };
    }
    case "screenshot":
      await need().screenshot(String(req.path));
      return { path: req.path };
    case "url":
      return { url: await need().url() };
    case "navigate":
      await need().navigate(String(req.url), timeoutMs);
      return { url: await need().url() };
    case "logs":
      return { lines: logs.splice(0, logs.length) };
    case "close":
      if (backend) await backend.close();
      backend = null;
      return {};
    case "shutdown":
      return {};
    default:
      throw new DriverError("unknown_command", "unknown command");
  }
}

async function main() {
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  send({ event: "ready", protocol: PROTOCOL, node: process.versions.node });
  for await (const line of rl) {
    if (!line.trim()) continue;
    let req;
    try {
      req = JSON.parse(line);
    } catch {
      send({ id: null, ok: false, error: { code: "bad_request", message: "invalid JSON" } });
      continue;
    }
    try {
      const result = await handle(req);
      send({ id: req.id, ok: true, result });
    } catch (e) {
      const message = String((e && e.message) || e).split("\n")[0].slice(0, 300);
      send({ id: req.id, ok: false, error: { code: (e && e.code) || "driver_error", message } });
    }
    if (req.cmd === "shutdown") break;
  }
  if (backend) await backend.close().catch(() => {});
  process.exit(0);
}

main();
