// SPDX-License-Identifier: Apache-2.0
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { GECKO_ID, buildManifest } from "../src/shared/manifest.js";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

describe("FP-08 §12.2 minimal-permission MV3 manifests", () => {
  for (const target of ["chromium", "firefox"] as const) {
    it(`${target}: no host access or content scripts until the user opts in`, () => {
      const m = buildManifest(target, "1.2.3");
      expect(m.manifest_version).toBe(3);
      expect(m.version).toBe("1.2.3");
      expect(m.permissions).toEqual(["activeTab", "alarms", "scripting", "storage"]);
      expect(m.optional_host_permissions).toEqual(["http://*/*", "https://*/*"]);
      for (const forbidden of ["host_permissions", "content_scripts", "web_accessible_resources", "externally_connectable"]) {
        expect(m).not.toHaveProperty(forbidden);
      }
      const csp = (m.content_security_policy as { extension_pages: string }).extension_pages;
      expect(csp).toContain("script-src 'self'");
      expect(csp).not.toMatch(/unsafe-eval|unsafe-inline|https?:/);
      expect(m.incognito).toBe("not_allowed");
    });
  }

  it("[FP-08] differs per target only where the browsers require it", () => {
    const c = buildManifest("chromium", "1.0.0");
    const f = buildManifest("firefox", "1.0.0");
    expect(c.background).toEqual({ service_worker: "background.js" });
    expect(c).not.toHaveProperty("browser_specific_settings");
    expect(f.background).toEqual({ scripts: ["background.js"] });
    expect(f.browser_specific_settings).toMatchObject({
      gecko: { id: GECKO_ID, strict_min_version: "140.0", data_collection_permissions: { required: ["none"] } },
      gecko_android: { strict_min_version: "142.0" },
    });
    const strip = (m: Record<string, unknown>) => {
      const { background: _b, browser_specific_settings: _s, minimum_chrome_version: _v, ...rest } = m;
      return rest;
    };
    expect(strip(c)).toEqual(strip(f));
  });
});

describe("FP-08 build output for Chromium and Firefox", () => {
  let out: string;

  beforeAll(() => {
    out = mkdtempSync(join(tmpdir(), "bctest-capture-build-"));
    execFileSync(process.execPath, [join(root, "scripts/build.mjs"), "--out", out], { cwd: root, stdio: "pipe" });
  }, 60_000);

  afterAll(() => {
    if (out) rmSync(out, { recursive: true, force: true });
  });

  for (const target of ["chromium", "firefox"] as const) {
    it(`${target}: contains every file the manifest references and no remote or dynamic code`, () => {
      const dir = join(out, target);
      const manifest = JSON.parse(readFileSync(join(dir, "manifest.json"), "utf8")) as Record<string, unknown>;
      expect(manifest).toEqual(buildManifest(target, JSON.parse(readFileSync(join(root, "package.json"), "utf8")).version));
      const referenced = [
        "background.js",
        "content.js",
        "popup.html",
        "popup.js",
        "options.html",
        "options.js",
        "preview.html",
        "preview.js",
        ...Object.values(manifest.icons as Record<string, string>),
      ];
      for (const f of referenced) expect(existsSync(join(dir, f)), f).toBe(true);
      for (const f of readdirSync(dir).filter((n) => n.endsWith(".js"))) {
        const js = readFileSync(join(dir, f), "utf8");
        expect(js, f).not.toMatch(/\beval\(|new Function\(|importScripts\(/);
        expect(js, f).not.toMatch(/__TARGET__|__VERSION__/);
      }
      for (const f of readdirSync(dir).filter((n) => n.endsWith(".html"))) {
        const html = readFileSync(join(dir, f), "utf8");
        expect(html, f).not.toMatch(/<script(?![^>]*src="[a-z]+\.js")/);
        expect(html, f).not.toMatch(/(src|href|action)="(https?:)?\/\//);
      }
      const png = readFileSync(join(dir, "icons/icon-16.png"));
      expect(png.subarray(1, 4).toString("ascii")).toBe("PNG");
    });
  }

  it("bundles a page hook that is self-contained when serialized by scripting.executeScript", () => {
    const js = readFileSync(join(out, "chromium", "background.js"), "utf8");
    const start = js.indexOf("function pageHook(");
    expect(start).toBeGreaterThan(-1);
    let depth = 0;
    let end = -1;
    for (let i = js.indexOf("{", start); i < js.length; i++) {
      if (js[i] === "{") depth++;
      else if (js[i] === "}" && --depth === 0) {
        end = i + 1;
        break;
      }
    }
    const fn = js.slice(start, end);
    // no bundler helpers or module-scope references
    expect(fn).not.toMatch(/\b__\w+\(|\bimport_\w+|\brequire\(/);
    // compiles stand-alone (as the browser does with func.toString())
    expect(() => new Function(`return (${fn});`)()).not.toThrow();
  });

  it("[FP-08] passes Mozilla's addons-linter without errors or warnings", () => {
    const pkgJson = createRequire(import.meta.url).resolve("addons-linter/package.json");
    const bin = join(dirname(pkgJson), "bin", "addons-linter");
    const raw = execFileSync(process.execPath, [bin, join(out, "firefox"), "--output", "json"], { cwd: root, stdio: "pipe" }).toString();
    const result = JSON.parse(raw) as { summary: { errors: number; warnings: number }; errors: unknown[]; warnings: unknown[] };
    expect(result.errors).toEqual([]);
    expect(result.warnings).toEqual([]);
  }, 60_000);

  it("compiles target-specific code paths at build time", () => {
    // Firefox-only data collection consent is dead code in the Chromium bundle
    expect(readFileSync(join(out, "firefox", "preview.js"), "utf8")).toContain("data_collection");
    expect(readFileSync(join(out, "chromium", "preview.js"), "utf8")).not.toContain("data_collection");
  });
});
