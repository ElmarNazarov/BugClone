// SPDX-License-Identifier: Apache-2.0
/**
 * In-memory stand-ins for the small part of the Playwright API the executor uses. They model a
 * page as a list of elements so that selector resolution, step semantics and evidence recording
 * can be unit-tested without a browser. Real browsers are exercised by test/browsers and by the
 * Docker image test.
 */
import type { Browser, Page } from "playwright-core";

import type { BrowserName } from "../src/contract.js";
import type { BrowserLauncher } from "../src/launcher.js";
import type { DeviceDescriptor } from "../src/profile.js";

export interface FakeElement {
  tag?: string;
  testid?: string;
  role?: string;
  name?: string;
  text?: string;
  css?: string;
  visible?: boolean;
  value?: string;
  type?: string;
  checked?: boolean;
  options?: string[];
  /** Becomes present (count>0) only after this many count() polls. */
  appearsAfterPolls?: number;
  /** Text changes to this value after N reads. */
  textAfterReads?: { reads: number; text: string };
  onClick?: (page: FakePage) => void;
  clickThrows?: Error;
}

export class TimeoutError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TimeoutError";
  }
}

type Handler = (...args: unknown[]) => unknown;

class Emitter {
  handlers = new Map<string, Handler[]>();
  on(event: string, handler: Handler): this {
    const list = this.handlers.get(event) ?? [];
    list.push(handler);
    this.handlers.set(event, list);
    return this;
  }
  emit(event: string, ...args: unknown[]): void {
    for (const h of this.handlers.get(event) ?? []) h(...args);
  }
}

export class FakeLocator {
  private reads = 0;
  constructor(
    private readonly page: FakePage,
    private readonly predicate: (e: FakeElement) => boolean,
    private readonly index: number | null = null,
  ) {}

  private all(): FakeElement[] {
    return this.page.elements.filter((e) => {
      if (e.appearsAfterPolls !== undefined && this.page.polls < e.appearsAfterPolls) return false;
      return this.predicate(e);
    });
  }

  private one(): FakeElement {
    const all = this.all();
    const el = this.index === null ? all[0] : all[this.index];
    if (!el || (this.index === null && all.length !== 1)) {
      throw new TimeoutError("locator.action: Timeout 100ms exceeded.\nCall log:\n  - waiting for locator");
    }
    return el;
  }

  async count(): Promise<number> {
    this.page.polls += 1;
    return this.all().length;
  }
  nth(i: number): FakeLocator {
    return new FakeLocator(this.page, this.predicate, i);
  }
  first(): FakeLocator {
    return this.nth(0);
  }
  async click(opts?: { button?: string }): Promise<void> {
    const el = this.one();
    if (el.clickThrows) throw el.clickThrows;
    this.page.calls.push(`click${opts?.button === "right" ? ":right" : ""}:${el.testid ?? el.name ?? el.text ?? "?"}`);
    el.onClick?.(this.page);
  }
  async dblclick(): Promise<void> {
    const el = this.one();
    this.page.calls.push(`dblclick:${el.testid ?? "?"}`);
  }
  async fill(value: string): Promise<void> {
    const el = this.one();
    el.value = value;
    this.page.calls.push(`fill:${el.testid ?? "?"}`);
  }
  async selectOption(value: string): Promise<string[]> {
    const el = this.one();
    if (!el.options?.includes(value)) throw new Error(`selectOption: option ${value} not found`);
    el.value = value;
    return [value];
  }
  async press(key: string): Promise<void> {
    this.page.calls.push(`press:${key}`);
    this.one();
  }
  async setChecked(checked: boolean): Promise<void> {
    this.one().checked = checked;
  }
  async isChecked(): Promise<boolean> {
    return Boolean(this.one().checked);
  }
  async getAttribute(name: string): Promise<string | null> {
    const el = this.one();
    return name === "type" ? (el.type ?? null) : null;
  }
  async inputValue(): Promise<string> {
    return this.one().value ?? "";
  }
  async innerText(): Promise<string> {
    const el = this.one();
    this.reads += 1;
    if (el.textAfterReads && this.reads > el.textAfterReads.reads) return el.textAfterReads.text;
    return el.text ?? "";
  }
  async evaluate<T>(fn: (el: { tagName: string }) => T): Promise<T> {
    const el = this.one();
    return fn({ tagName: (el.tag ?? "div").toUpperCase() });
  }
  async isVisible(): Promise<boolean> {
    const all = this.all();
    const el = this.index === null ? all[0] : all[this.index];
    return Boolean(el && el.visible !== false);
  }
  async waitFor(opts: { state: string }): Promise<void> {
    const all = this.all();
    const el = this.index === null ? all[0] : all[this.index];
    const visible = Boolean(el && el.visible !== false);
    if (opts.state === "visible" && !visible) throw new TimeoutError("locator.waitFor: Timeout 100ms exceeded.");
    if (opts.state === "hidden" && visible) throw new TimeoutError("locator.waitFor: Timeout 100ms exceeded.");
    if (opts.state === "attached" && !el) throw new TimeoutError("locator.waitFor: Timeout 100ms exceeded.");
    if (opts.state === "detached" && el) throw new TimeoutError("locator.waitFor: Timeout 100ms exceeded.");
  }
  async screenshot(): Promise<Buffer> {
    this.one();
    return Buffer.from("element-png");
  }
}

export interface FakeRoute {
  url: string;
  outcome: "continue" | "abort" | null;
}

export class FakePage extends Emitter {
  elements: FakeElement[] = [];
  currentUrl = "about:blank";
  polls = 0;
  calls: string[] = [];
  gotoStatus = 200;
  gotoThrows: Error | null = null;
  context!: FakeContext;
  keyboard = {
    press: async (key: string): Promise<void> => {
      this.calls.push(`keyboard:${key}`);
    },
  };

  async goto(url: string): Promise<{ status(): number } | null> {
    this.calls.push(`goto:${url}`);
    // Route every navigation through the context guard like Playwright does.
    const allowed = await this.context.routeRequest(url, "document");
    if (!allowed) {
      throw new Error(`page.goto: net::ERR_BLOCKED_BY_CLIENT at ${url}`);
    }
    if (this.gotoThrows) throw this.gotoThrows;
    this.currentUrl = url;
    const status = this.gotoStatus;
    return { status: () => status };
  }
  url(): string {
    return this.currentUrl;
  }
  getByTestId(id: string): FakeLocator {
    return new FakeLocator(this, (e) => e.testid === id);
  }
  getByRole(role: string, opts?: { name?: string }): FakeLocator {
    return new FakeLocator(this, (e) => e.role === role && (!opts?.name || (e.name ?? "").includes(opts.name)));
  }
  getByText(text: string): FakeLocator {
    return new FakeLocator(this, (e) => (e.text ?? "").includes(text));
  }
  locator(selector: string): FakeLocator {
    const css = selector.replace(/^css=/, "");
    return new FakeLocator(this, (e) => e.css === css);
  }
  async waitForURL(pred: (u: URL) => boolean): Promise<void> {
    if (!pred(new URL(this.currentUrl))) throw new TimeoutError("page.waitForURL: Timeout 100ms exceeded.");
  }
  async waitForLoadState(): Promise<void> {}
  async screenshot(): Promise<Buffer> {
    return Buffer.from(`page-png:${this.currentUrl}`);
  }
}

export class FakeContext extends Emitter {
  pages: FakePage[] = [];
  routeHandler: ((route: unknown) => Promise<void>) | null = null;
  options: Record<string, unknown>;
  closed = false;
  fixedTime: Date | null = null;
  clock = {
    setFixedTime: async (d: Date): Promise<void> => {
      this.fixedTime = d;
    },
  };
  constructor(
    options: Record<string, unknown>,
    private readonly setup: (page: FakePage) => void,
  ) {
    super();
    this.options = options;
  }
  async route(_pattern: string, handler: (route: unknown) => Promise<void>): Promise<void> {
    this.routeHandler = handler;
  }
  async routeWebSocket(): Promise<void> {}
  async newPage(): Promise<FakePage> {
    const page = new FakePage();
    page.context = this;
    this.setup(page);
    this.pages.push(page);
    return page;
  }
  /** Simulate a request through the installed route handler; returns true when continued. */
  async routeRequest(url: string, resourceType = "fetch"): Promise<boolean> {
    if (!this.routeHandler) return true;
    let outcome: "continue" | "abort" | null = null;
    const request = {
      url: () => url,
      method: () => "GET",
      resourceType: () => resourceType,
      failure: () => ({ errorText: "net::ERR_BLOCKED_BY_CLIENT" }),
    };
    await this.routeHandler({
      request: () => request,
      continue: async () => {
        outcome = "continue";
      },
      abort: async () => {
        outcome = "abort";
      },
    });
    if (outcome === "abort") this.emit("requestfailed", request);
    return outcome === "continue";
  }
  async close(): Promise<void> {
    this.closed = true;
  }
}

export class FakeBrowser {
  contexts: FakeContext[] = [];
  closed = false;
  constructor(
    private readonly setup: (page: FakePage) => void,
    private readonly versionString = "fake-1.0",
    private readonly contextThrows: Error | null = null,
  ) {}
  async newContext(options: Record<string, unknown>): Promise<FakeContext> {
    if (this.contextThrows) throw this.contextThrows;
    const ctx = new FakeContext(options, this.setup);
    this.contexts.push(ctx);
    return ctx;
  }
  version(): string {
    return this.versionString;
  }
  async close(): Promise<void> {
    this.closed = true;
  }
}

export interface FakeLauncherOptions {
  setup?: (page: FakePage) => void;
  unavailable?: BrowserName[];
  contextThrows?: Error;
  devices?: Record<string, DeviceDescriptor>;
  /** Page screenshot bytes per engine (real PNGs for the screenshot-diff tests). */
  screenshots?: Partial<Record<BrowserName, Buffer>>;
  /** Version string reported by the engine (default `<name>-fake-1.0`). */
  versions?: Partial<Record<BrowserName, string>>;
}

export function fakeLauncher(opts: FakeLauncherOptions = {}): BrowserLauncher & { browsers: Map<BrowserName, FakeBrowser> } {
  const browsers = new Map<BrowserName, FakeBrowser>();
  return {
    browsers,
    async launch(name: BrowserName) {
      if (opts.unavailable?.includes(name)) {
        throw new Error(`browserType.launch: Executable doesn't exist at /ms-playwright/${name}\nLooks like Playwright was just installed`);
      }
      const shot = opts.screenshots?.[name];
      const setup = (page: FakePage): void => {
        opts.setup?.(page);
        if (shot) page.screenshot = async () => shot;
      };
      const b = new FakeBrowser(setup, opts.versions?.[name] ?? `${name}-fake-1.0`, opts.contextThrows ?? null);
      browsers.set(name, b);
      return { browser: b as unknown as Browser, version: b.version() };
    },
    async devices() {
      return opts.devices ?? { "Pixel 7": { userAgent: "UA-Pixel", deviceScaleFactor: 2.625, isMobile: true, hasTouch: true } };
    },
  };
}

export function asPage(p: FakePage): Page {
  return p as unknown as Page;
}

export function firstPage(launcher: ReturnType<typeof fakeLauncher>, browser: BrowserName = "chromium"): FakePage {
  const page = launcher.browsers.get(browser)?.contexts[0]?.pages[0];
  if (!page) throw new Error("no page");
  return page;
}
