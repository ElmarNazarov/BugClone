// SPDX-License-Identifier: Apache-2.0
import { beforeAll, describe, expect, it } from "vitest";
import type { BackgroundRequest, ContentCommand } from "../src/shared/messages.js";

type Listener = (msg: ContentCommand, sender: unknown, sendResponse: (r: unknown) => void) => boolean | undefined;

const sentToBackground: BackgroundRequest[] = [];
let listener: Listener | null = null;

beforeAll(async () => {
  (globalThis as unknown as { chrome: unknown }).chrome = {
    runtime: {
      sendMessage: async (msg: BackgroundRequest) => {
        sentToBackground.push(msg);
        return { ok: true };
      },
      onMessage: {
        addListener: (fn: Listener) => {
          listener = fn;
        },
      },
    },
  };
  document.body.innerHTML = `<main><label for="n">Name</label><input id="n" type="text" value="Alice Example">
    <button data-testid="save">Save</button><p>Contact bob@example.com</p></main>`;
  await import("../src/content/index.js");
});

function command<T = { ok: boolean }>(msg: ContentCommand): Promise<T> {
  return new Promise((resolve) => {
    const r = listener!(msg, {}, (v) => resolve(v as T));
    if (r === false || r === undefined) return;
  });
}

const settle = (ms = 650) => new Promise((r) => setTimeout(r, ms));
const NONCE = "f".repeat(32);

describe("§12.2 content script (opt-in recorder in the page)", () => {
  it("does nothing until configured by the background", async () => {
    document.querySelector("button")!.click();
    await settle();
    expect(sentToBackground).toEqual([]);
    expect(document.getElementById("bugclone-capture-indicator")).toBeNull();
  });

  it("shows a persistent recording indicator and records the initial navigation", async () => {
    await command({
      type: "content/configure",
      session_id: "s1",
      nonce: NONCE,
      started_epoch_ms: Date.now() - 1000,
      allowlist: [location.origin === "null" ? "http://localhost:3000" : location.origin],
      state: "recording",
    });
    expect(document.getElementById("bugclone-capture-indicator")).not.toBeNull();
    await settle();
    const batch = sentToBackground.find((m) => m.type === "capture/items");
    expect(batch).toBeDefined();
    if (batch?.type !== "capture/items") throw new Error("unexpected");
    expect(batch.session_id).toBe("s1");
    expect(batch.items[0]!.event.type).toBe("navigation");
  });

  it("ignores synthetic (untrusted) clicks so page scripts cannot forge steps", async () => {
    sentToBackground.length = 0;
    document.querySelector("button")!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await settle();
    expect(sentToBackground.filter((m) => m.type === "capture/items")).toEqual([]);
  });

  it("accepts hook observations only with the session nonce and redacts them", async () => {
    sentToBackground.length = 0;
    const post = (nonce: string, message: string) =>
      window.dispatchEvent(
        new MessageEvent("message", {
          source: window,
          data: {
            source: "bugclone-capture-hook",
            nonce,
            payload: { type: "console", data: { kind: "console", message, error_class: "Error", source: null, epoch_ms: Date.now() } },
          },
        }),
      );
    post("forged", "should be ignored");
    post(NONCE, "failed for carol@example.com");
    await settle();
    const batch = sentToBackground.find((m) => m.type === "capture/items");
    if (batch?.type !== "capture/items") throw new Error("expected a batch");
    expect(batch.items).toHaveLength(1);
    const item = batch.items[0]!;
    if (item.kind !== "console") throw new Error("unexpected");
    expect(item.record.message).toBe("failed for [email]");
    expect(batch.redactions.email).toBe(1);
  });

  it("returns a masked DOM snapshot without the indicator or input values", async () => {
    const r = await command<{ ok: boolean; html: string; redactions: Record<string, number> }>({ type: "content/dom-snapshot" });
    expect(r.ok).toBe(true);
    expect(r.html).toContain("data-testid=\"save\"");
    expect(r.html).not.toContain("Alice Example");
    expect(r.html).not.toContain("bob@example.com");
    expect(r.html).not.toContain("bugclone-capture-indicator");
    expect(r.redactions.email).toBe(1);
  });

  it("hides the indicator for screenshots and removes it when stopped", async () => {
    const host = document.getElementById("bugclone-capture-indicator")!;
    await command({ type: "content/indicator", visible: false });
    expect(host.style.display).toBe("none");
    await command({ type: "content/indicator", visible: true });
    expect(host.style.display).toBe("");
    await command({ type: "content/state", state: "stopped" });
    expect(document.getElementById("bugclone-capture-indicator")).toBeNull();
  });
});
