// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { scaleRects } from "../src/background/mask.js";
import type { ExportFile } from "../src/shared/bundle.js";
import { normalizeApiBaseUrl, uploadConfigured, validateSettings } from "../src/shared/settings.js";
import { DEFAULT_SETTINGS, type Settings } from "../src/shared/types.js";
import { UploadError, uploadExport, type FetchLike } from "../src/shared/upload.js";
import { buildZip, crc32 } from "../src/shared/zip.js";
import { snapshotSrcdoc } from "../src/ui/srcdoc.js";

const enc = new TextEncoder();

/** Minimal reader for stored zips: returns name -> bytes from the central directory. */
function readZip(zip: Uint8Array): Map<string, Uint8Array> {
  const v = new DataView(zip.buffer, zip.byteOffset, zip.byteLength);
  const eocd = zip.length - 22;
  expect(v.getUint32(eocd, true)).toBe(0x06054b50);
  const count = v.getUint16(eocd + 10, true);
  let p = v.getUint32(eocd + 16, true);
  const out = new Map<string, Uint8Array>();
  for (let i = 0; i < count; i++) {
    expect(v.getUint32(p, true)).toBe(0x02014b50);
    const crc = v.getUint32(p + 16, true);
    const size = v.getUint32(p + 20, true);
    const nameLen = v.getUint16(p + 28, true);
    const local = v.getUint32(p + 42, true);
    const name = new TextDecoder().decode(zip.subarray(p + 46, p + 46 + nameLen));
    expect(v.getUint32(local, true)).toBe(0x04034b50);
    const dataStart = local + 30 + v.getUint16(local + 26, true) + v.getUint16(local + 28, true);
    const data = zip.subarray(dataStart, dataStart + size);
    expect(crc32(data)).toBe(crc);
    out.set(name, data);
    p += 46 + nameLen;
  }
  return out;
}

describe("[FR-06] zip export", () => {
  it("computes standard CRC-32", () => {
    expect(crc32(enc.encode("123456789"))).toBe(0xcbf43926);
    expect(crc32(new Uint8Array())).toBe(0);
  });

  it("writes a deterministic stored archive readable entry by entry", () => {
    const entries = [
      { name: "capture.bugclone-evidence.json", data: enc.encode('{"a":1}\n') },
      { name: "screenshot-1.png", data: new Uint8Array([1, 2, 3, 4]) },
    ];
    const a = buildZip(entries);
    expect(buildZip(entries)).toEqual(a);
    const files = readZip(a);
    expect([...files.keys()]).toEqual(["capture.bugclone-evidence.json", "screenshot-1.png"]);
    expect(files.get("screenshot-1.png")).toEqual(new Uint8Array([1, 2, 3, 4]));
  });

  it("rejects traversal and absolute entry names", () => {
    for (const name of ["../x", "/abs", "a//b", "", "a/../b", "C:\\x"]) {
      expect(() => buildZip([{ name, data: new Uint8Array() }])).toThrow(/invalid zip entry name/);
    }
  });
});

describe("[FR-06] upload settings", () => {
  it("allows https anywhere and plain http only for a local API", () => {
    expect(normalizeApiBaseUrl("https://bugclone.example.test/")).toEqual({ url: "https://bugclone.example.test", origin: "https://bugclone.example.test" });
    expect(normalizeApiBaseUrl("http://127.0.0.1:7460/api/v1")).toEqual({ url: "http://127.0.0.1:7460", origin: "http://127.0.0.1:7460" });
    expect(normalizeApiBaseUrl("http://localhost:7460")).toMatchObject({ origin: "http://localhost:7460" });
    expect(normalizeApiBaseUrl("http://bugclone.example.test")).toMatch(/only allowed for a local API/);
    expect(normalizeApiBaseUrl("https://u:p@bugclone.example.test")).toMatch(/credentials/);
    expect(normalizeApiBaseUrl("https://bugclone.example.test/?x=1")).toMatch(/query/);
    expect(normalizeApiBaseUrl("ftp://x")).toMatch(/http/);
    expect(normalizeApiBaseUrl("nope")).toMatch(/absolute URL/);
  });

  it("requires token and project for uploads and returns a single-origin permission pattern", () => {
    const bad = validateSettings({ api_base_url: "https://bugclone.example.test" });
    expect(bad.ok).toBe(false);
    expect(Object.keys(bad.errors).sort()).toEqual(["api_token", "project_id"]);
    const good = validateSettings({ api_base_url: " https://bugclone.example.test/api/v1/ ", api_token: "tok", project_id: "prj_1", session_ttl_minutes: 30 });
    expect(good.ok).toBe(true);
    expect(good.apiOriginPattern).toBe("https://bugclone.example.test/*");
    expect(good.settings.api_base_url).toBe("https://bugclone.example.test");
    expect(uploadConfigured(good.settings)).toBe(true);
  });

  it("validates ids, token whitespace and TTL bounds; upload stays optional", () => {
    const v = validateSettings({ case_id: "a b", api_token: "x y", session_ttl_minutes: 1 });
    expect(Object.keys(v.errors).sort()).toEqual(["api_token", "case_id", "session_ttl_minutes"]);
    const none = validateSettings({});
    expect(none.ok).toBe(true);
    expect(none.apiOriginPattern).toBeNull();
    expect(uploadConfigured(none.settings)).toBe(false);
  });
});

function file(name: string, role: ExportFile["role"], media_type = "application/octet-stream"): ExportFile {
  return { name, role, media_type, data: enc.encode(name), sha256: "0".repeat(64) };
}

interface Call {
  url: string;
  init: RequestInit;
}

function fakeFetch(handler: (url: string, init: RequestInit, n: number) => Response): { fetch: FetchLike; calls: Call[] } {
  const calls: Call[] = [];
  return {
    calls,
    fetch: async (url, init) => {
      calls.push({ url, init });
      return handler(url, init, calls.length);
    },
  };
}

async function failure(p: Promise<unknown>): Promise<UploadError> {
  try {
    await p;
  } catch (e) {
    if (e instanceof UploadError) return e;
    throw e;
  }
  throw new Error("expected an UploadError");
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const SETTINGS: Settings = { ...DEFAULT_SETTINGS, api_base_url: "https://bugclone.example.test", api_token: "tok_secret", project_id: "prj_1", case_id: "case_9" };

describe("[FR-06] upload to the configured BugClone API", () => {
  it("uploads artifacts then the bundle with their roles and attaches them to the case", async () => {
    const { fetch, calls } = fakeFetch((url, _init, n) =>
      url.endsWith("/projects/prj_1/artifacts") ? json(201, { id: `art_${n}`, status: "PENDING_SCAN" }) : json(201, { artifact_id: "x" }),
    );
    const files = [file("screenshot-1.png", "screenshot", "image/png"), file("console-errors.log", "log", "text/plain")];
    const report = await uploadExport(SETTINGS, files, file("capture.bugclone-evidence.json", "evidence_bundle", "application/json"), fetch);
    expect(calls.map((c) => c.url)).toEqual([
      "https://bugclone.example.test/api/v1/projects/prj_1/artifacts",
      "https://bugclone.example.test/api/v1/projects/prj_1/artifacts",
      "https://bugclone.example.test/api/v1/projects/prj_1/artifacts",
      "https://bugclone.example.test/api/v1/cases/case_9/artifacts",
      "https://bugclone.example.test/api/v1/cases/case_9/artifacts",
      "https://bugclone.example.test/api/v1/cases/case_9/artifacts",
    ]);
    const first = calls[0]!.init;
    expect((first.headers as Record<string, string>).Authorization).toBe("Bearer tok_secret");
    expect(first.credentials).toBe("omit");
    const form = first.body as FormData;
    expect(form.get("role")).toBe("screenshot");
    expect(form.get("media_type")).toBe("image/png");
    expect((form.get("file") as File).name).toBe("screenshot-1.png");
    expect(((calls[2]!.init.body as FormData).get("role"))).toBe("evidence_bundle");
    expect(JSON.parse(calls[5]!.init.body as string)).toEqual({ artifact_id: "art_3", role: "evidence_bundle" });
    expect(report).toMatchObject({ bundle_artifact_id: "art_3", case_id: "case_9" });
    expect(report.files.every((f) => f.attached_to_case)).toBe(true);
  });

  it("surfaces API error envelopes, including approval requirements", async () => {
    const { fetch } = fakeFetch(() =>
      json(403, { error: { code: "APPROVAL_REQUIRED", message: "Upload needs approval", details: { approval_id: "apr_1" }, retryable: false } }),
    );
    const err = await failure(uploadExport(SETTINGS, [], file("b.json", "evidence_bundle"), fetch));
    expect(err).toMatchObject({ code: "APPROVAL_REQUIRED", httpStatus: 403, approvalId: "apr_1" });
  });

  it("maps network failures and malformed responses to typed errors without leaking the token", async () => {
    const down: FetchLike = async () => {
      throw new TypeError("Failed to fetch");
    };
    const e1 = await failure(uploadExport(SETTINGS, [], file("b.json", "evidence_bundle"), down));
    expect(e1.code).toBe("BACKEND_UNAVAILABLE");
    const { fetch } = fakeFetch(() => json(201, { nope: true }));
    const e2 = await failure(uploadExport(SETTINGS, [], file("b.json", "evidence_bundle"), fetch));
    expect(e2.code).toBe("INVALID_RESPONSE");
    const { fetch: html } = fakeFetch(() => new Response("<h1>502</h1>", { status: 502, statusText: "Bad Gateway" }));
    const e3 = await failure(uploadExport(SETTINGS, [], file("b.json", "evidence_bundle"), html));
    expect(e3).toMatchObject({ code: "HTTP_502", message: "Bad Gateway" });
    for (const e of [e1, e2, e3]) expect(String(e.message)).not.toContain("tok_secret");
  });

  it("refuses to upload when not configured", async () => {
    const { fetch, calls } = fakeFetch(() => json(201, {}));
    const e = await failure(uploadExport(DEFAULT_SETTINGS, [], file("b.json", "evidence_bundle"), fetch));
    expect(e.code).toBe("NOT_CONFIGURED");
    expect(calls).toHaveLength(0);
  });

  it("skips case attachment when no case is configured", async () => {
    const { fetch, calls } = fakeFetch(() => json(201, { id: "art_1", status: "READY" }));
    const r = await uploadExport({ ...SETTINGS, case_id: "" }, [], file("b.json", "evidence_bundle"), fetch);
    expect(calls).toHaveLength(1);
    expect(r.case_id).toBeNull();
  });
});

describe("TH-05 preview and screenshot masking helpers", () => {
  it("blocks all network access from the DOM snapshot preview", () => {
    const doc = snapshotSrcdoc('<!DOCTYPE html>\n<html lang="en"><head><link rel="stylesheet" href="https://x.test/a.css"></head><body></body></html>');
    expect(doc.indexOf("Content-Security-Policy")).toBeLessThan(doc.indexOf("<link"));
    expect(doc).toContain("default-src 'none'");
    expect(snapshotSrcdoc("<p>x</p>")).toMatch(/^<!DOCTYPE html><html><head><meta http-equiv="Content-Security-Policy"/);
    expect(snapshotSrcdoc("<html><body>x</body></html>")).toContain("<html><head><meta");
  });

  it("scales CSS rectangles to device pixels, pads and clamps them", () => {
    expect(scaleRects([{ x: 10, y: 10, width: 100, height: 20 }], { width: 800, height: 600 }, { width: 1600, height: 1200 })).toEqual([
      { x: 16, y: 16, width: 208, height: 48 },
    ]);
    expect(scaleRects([{ x: 790, y: -50, width: 100, height: 20 }], { width: 800, height: 600 }, { width: 800, height: 600 })).toEqual([]);
    expect(scaleRects([{ x: 790, y: 590, width: 100, height: 100 }], { width: 800, height: 600 }, { width: 800, height: 600 })).toEqual([
      { x: 788, y: 588, width: 12, height: 12 },
    ]);
  });
});
