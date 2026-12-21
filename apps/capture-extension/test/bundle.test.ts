// SPDX-License-Identifier: Apache-2.0
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import Ajv2020Module from "ajv/dist/2020.js";
import addFormatsModule from "ajv-formats";
import { describe, expect, it } from "vitest";
import { base64ToBytes, browserLabel, buildExport, bytesToBase64, emptySelection, sha256Hex } from "../src/shared/bundle.js";
import { addArtifact, addRedactions, appendItems, transition } from "../src/shared/session.js";
import type { CaptureSession, EvidenceBundle } from "../src/shared/types.js";
import { ORIGIN, T0, clickItem, consoleItem, networkItem, newSession } from "./helpers.js";

const here = dirname(fileURLToPath(import.meta.url));
const schemaPath = resolve(here, "../../../schemas/evidence-bundle.v1.json");
const hasSchema = existsSync(schemaPath);

type AjvCtor = new (opts: object) => {
  compile: (s: object) => ((d: unknown) => boolean) & { errors?: unknown };
};
const Ajv2020 = ((Ajv2020Module as unknown as { default?: AjvCtor }).default ?? Ajv2020Module) as unknown as AjvCtor;
const addFormats = ((addFormatsModule as unknown as { default?: unknown }).default ?? addFormatsModule) as (a: unknown) => void;

function validator() {
  const ajv = new Ajv2020({ strict: false, allErrors: true });
  addFormats(ajv);
  return ajv.compile(JSON.parse(readFileSync(schemaPath, "utf8")));
}

async function sessionWithEverything(): Promise<CaptureSession> {
  const s = newSession();
  appendItems(s, [clickItem(100), networkItem(200), consoleItem(300)], ORIGIN, T0 + 400);
  const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 1, 2, 3]);
  const html = new TextEncoder().encode("<!DOCTYPE html><html><body>[masked]</body></html>");
  addArtifact(
    s,
    { id: "shot", kind: "screenshot", name: "screenshot-1.png", media_type: "image/png", sha256: await sha256Hex(png), bytes: png.length, data_base64: bytesToBase64(png), relative_ms: 350, notes: [] },
    T0 + 450,
  );
  addArtifact(
    s,
    { id: "dom", kind: "dom_snapshot", name: "dom-snapshot-1.html", media_type: "text/html", sha256: await sha256Hex(html), bytes: html.length, data_base64: bytesToBase64(html), relative_ms: 360, notes: [] },
    T0 + 460,
  );
  addRedactions(s, { email: 2, "query_param:access_token": 1, input_value: 3 });
  transition(s, "stopped", T0 + 500);
  return s;
}

describe("[FR-06] EvidenceBundle export (.bugclone-evidence.json with hash refs)", () => {
  it.skipIf(!hasSchema)("produces a bundle valid against schemas/evidence-bundle.v1.json", async () => {
    const out = await buildExport(await sessionWithEverything(), emptySelection(), { now: new Date(T0 + 1000), recorderVersion: "0.9.0" });
    const validate = validator();
    const ok = validate(JSON.parse(new TextDecoder().decode(out.bundleFile.data)));
    expect(validate.errors ?? null).toBeNull();
    expect(ok).toBe(true);
    expect(out.bundleFile.name).toMatch(/^capture-2026-12-20T09-00-00\.bugclone-evidence\.json$/);
    expect(out.bundle).toMatchObject({
      schema_version: "bugclone.evidence-bundle.v1",
      recorder: "bugclone-capture",
      recorder_version: "0.9.0",
      browser: "Chrome/143",
      origin_allowlist: [ORIGIN],
      created_at: "2026-12-20T09:00:01.000Z",
    });
  });

  it("references every artifact by sha256 and lists matching artifact entries", async () => {
    const out = await buildExport(await sessionWithEverything(), emptySelection(), { now: new Date(T0), recorderVersion: "0.9.0" });
    expect(out.files.map((f) => [f.name, f.role])).toEqual([
      ["screenshot-1.png", "screenshot"],
      ["dom-snapshot-1.html", "other"],
      ["network.json", "other"],
      ["console-errors.log", "log"],
    ]);
    for (const f of out.files) {
      expect(f.sha256).toBe(await sha256Hex(f.data));
      expect(out.bundle.artifacts).toContainEqual({ name: f.name, sha256: f.sha256, media_type: f.media_type, bytes: f.data.byteLength });
    }
    const refs = new Set(out.bundle.events.flatMap((e) => e.artifact_refs));
    for (const ref of refs) expect(out.files.some((f) => `sha256:${f.sha256}` === ref)).toBe(true);
    const net = out.bundle.events.find((e) => e.type === "network")!;
    expect(net.artifact_refs).toEqual([`sha256:${out.files[2]!.sha256}`]);
    const consoleLog = new TextDecoder().decode(out.files[3]!.data);
    expect(consoleLog).toMatch(/^2026-12-20T09:00:00\.300Z ERROR \[console\] TypeError: x is undefined event=e00003\n$/);
  });

  it("applies the reviewer's exclusions and manual masks", async () => {
    const s = await sessionWithEverything();
    const sel = emptySelection();
    sel.excludedEvents.add("e00002"); // the network request
    sel.excludedArtifacts.add("dom");
    const masked = new Uint8Array([9, 9, 9]);
    sel.replacedArtifacts.set("shot", { data: masked, notes: ["2 region(s) masked manually in screenshot-1.png"] });
    const out = await buildExport(s, sel, { now: new Date(T0), recorderVersion: "0.9.0" });
    expect(out.files.map((f) => f.name)).toEqual(["screenshot-1.png", "console-errors.log"]);
    expect(out.files[0]!.sha256).toBe(await sha256Hex(masked));
    expect(out.bundle.events.some((e) => e.type === "network")).toBe(false);
    const shotEvent = out.bundle.events.find((e) => e.type === "screenshot")!;
    expect(shotEvent.artifact_refs).toEqual([`sha256:${out.files[0]!.sha256}`]);
    expect(out.bundle.events.filter((e) => e.type === "marker")).toHaveLength(0); // dom marker dropped with its artifact
    expect(out.bundle.redactions).toEqual(
      expect.arrayContaining([
        "2 region(s) masked manually in screenshot-1.png",
        "events removed in review (1)",
        "network requests removed in review (1)",
        "artifacts removed in review (1)",
        "emails masked (2)",
        "query parameter 'access_token' stripped (1)",
        "input values masked (3)",
      ]),
    );
  });

  it("orders events chronologically regardless of arrival order", async () => {
    const s = newSession();
    appendItems(s, [clickItem(900), networkItem(50), consoleItem(400)], ORIGIN, T0 + 1000);
    transition(s, "stopped", T0 + 1001);
    const out = await buildExport(s, emptySelection(), { now: new Date(T0), recorderVersion: "0.9.0" });
    expect(out.bundle.events.map((e) => [e.relative_ms, e.type])).toEqual([
      [50, "network"],
      [400, "console_error"],
      [900, "click"],
    ]);
  });

  it("exports an empty but valid bundle when everything was removed", async () => {
    const s = newSession();
    transition(s, "stopped", T0 + 1);
    const out = await buildExport(s, emptySelection(), { now: new Date(T0), recorderVersion: "0.9.0" });
    expect(out.files).toEqual([]);
    expect(out.bundle.events).toEqual([]);
    if (hasSchema) expect(validator()(out.bundle as EvidenceBundle)).toBe(true);
  });

  it("round-trips base64 and labels browsers without the full user agent", () => {
    const bytes = new Uint8Array(70_000).map((_, i) => i % 251);
    expect(base64ToBytes(bytesToBase64(bytes))).toEqual(bytes);
    expect(browserLabel("Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0")).toBe("Firefox/146");
    expect(browserLabel("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")).toBe("Chrome/143");
    expect(browserLabel("Mozilla/5.0 Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0")).toBe("Edge/143");
    expect(browserLabel("curl/8")).toBeNull();
  });
});
