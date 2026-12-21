// SPDX-License-Identifier: Apache-2.0
// T-10: a synthetic secret canary planted in every channel the recorder sees must not reach the
// exported evidence (the files a user uploads to BugClone and that later reach analysis).
import { describe, expect, it } from "vitest";
import { buildExport, emptySelection } from "../src/shared/bundle.js";
import { processHookPayload, type ProcessContext } from "../src/shared/capture.js";
import type { CaptureItem } from "../src/shared/messages.js";
import { appendItems, transition } from "../src/shared/session.js";
import { ORIGIN, T0, newSession } from "./helpers.js";

// Synthetic canary, never a real credential.
const CANARY = "bcCanary7f3d9a1e5b2c8d4f6a0e9b7c";

function ctx(): ProcessContext {
  return { allowlist: [ORIGIN], startedEpochMs: T0, count: () => undefined, now: () => T0 + 900 };
}

function capture(payload: unknown): CaptureItem {
  const item = processHookPayload(payload, ctx());
  if (item === null) throw new Error("payload was rejected");
  return item;
}

describe("secret canaries in captured evidence", () => {
  it("[T-10] [FR-06] a canary in console text, request URLs and JSON responses never reaches the export", async () => {
    const items = [
      capture({
        type: "console",
        data: { kind: "error", message: `login failed api_key=${CANARY}`, error_class: "Error", source: `${ORIGIN}/app.js?sig=${CANARY}`, epoch_ms: T0 + 100 },
      }),
      capture({
        type: "network",
        data: {
          kind: "fetch",
          method: "POST",
          url: `${ORIGIN}/api/orders/7?access_token=${CANARY}&page=2`,
          status: 500,
          start_epoch_ms: T0 + 200,
          duration_ms: 12,
          error: null,
          initiator: "fetch",
          response_shape: { session: CANARY, nested: { token: CANARY, list: [CANARY] } },
        },
      }),
      capture({
        type: "network",
        data: { kind: "xhr", method: "GET", url: `https://tracker.other.test/p?uid=${CANARY}`, status: 204, start_epoch_ms: T0 + 300 },
      }),
    ];
    const s = newSession({ capture_json_shape: true });
    appendItems(s, items, ORIGIN, T0 + 400);
    transition(s, "stopped", T0 + 500);
    const out = await buildExport(s, emptySelection(), { now: new Date(T0 + 1000), recorderVersion: "0.9.0" });

    const decoder = new TextDecoder();
    const exported = [out.bundleFile, ...out.files].map((f) => decoder.decode(f.data));
    expect(out.files.length).toBeGreaterThan(0);
    for (const text of exported) expect(text).not.toContain(CANARY);
    expect(JSON.stringify(out.bundle)).not.toContain(CANARY);
    // the JSON response channel was exercised: its keys are kept, its values are not
    expect(exported.some((text) => text.includes("\"session\"") && text.includes("\"nested\""))).toBe(true);
    // the evidence itself is kept: the failing request and the console error are still exported
    expect(out.bundle.events.map((e) => e.type)).toEqual(expect.arrayContaining(["network", "error"]));
  });
});
