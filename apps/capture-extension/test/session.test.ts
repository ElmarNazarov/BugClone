// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import {
  addArtifact,
  addMarker,
  addRedactions,
  appendItems,
  canAddArtifact,
  isExpired,
  originOf,
  sanitizeDraft,
  summarize,
  transition,
} from "../src/shared/session.js";
import { LIMITS, type StoredArtifact } from "../src/shared/types.js";
import { ORIGIN, T0, clickItem, consoleItem, networkItem, newSession } from "./helpers.js";

function artifact(kind: StoredArtifact["kind"], size = 10, n = 1): StoredArtifact {
  return {
    id: `a${n}`,
    kind,
    name: `${kind}-${n}`,
    media_type: kind === "screenshot" ? "image/png" : "text/html",
    sha256: String(n).padStart(64, "0"),
    bytes: size,
    data_base64: "A".repeat(size),
    relative_ms: 5,
    notes: [],
  };
}

describe("FP-08 opt-in session state machine", () => {
  it("accepts items only while recording", () => {
    const s = newSession();
    expect(appendItems(s, [clickItem()], ORIGIN, T0 + 1).accepted).toBe(1);
    expect(transition(s, "paused", T0 + 2)).toBe(true);
    expect(appendItems(s, [clickItem()], ORIGIN, T0 + 3)).toMatchObject({ accepted: 0, reason: "not_recording" });
    expect(transition(s, "recording", T0 + 4)).toBe(true);
    expect(transition(s, "stopped", T0 + 5)).toBe(true);
    expect(appendItems(s, [clickItem()], ORIGIN, T0 + 6).accepted).toBe(0);
    expect(transition(s, "recording", T0 + 7)).toBe(false);
    expect(s.events).toHaveLength(1);
  });

  it("assigns sequential event ids and keeps network/console records linked to events", () => {
    const s = newSession();
    appendItems(s, [clickItem(), networkItem(), consoleItem()], ORIGIN, T0);
    expect(s.events.map((e) => [e.event_id, e.type])).toEqual([
      ["e00001", "click"],
      ["e00002", "network"],
      ["e00003", "console_error"],
    ]);
    expect(s.network[0]!.event_id).toBe("e00002");
    expect(s.console[0]!.event_id).toBe("e00003");
    expect(s.network[0]!.response_shape).toBeNull(); // JSON shape is opt-in
  });

  it("keeps JSON shapes only when the user enabled them", () => {
    const s = newSession({ capture_json_shape: true });
    appendItems(s, [networkItem()], ORIGIN, T0);
    expect(s.network[0]!.response_shape).toEqual({ id: "number" });
  });

  it("expires after the inactivity TTL (sliding)", () => {
    const s = newSession({ ttl_ms: 1000 });
    expect(isExpired(s, T0 + 999)).toBe(false);
    appendItems(s, [clickItem()], ORIGIN, T0 + 900);
    expect(isExpired(s, T0 + 1500)).toBe(false);
    expect(isExpired(s, T0 + 1901)).toBe(true);
  });

  it("summarizes counts for the popup", () => {
    const s = newSession();
    appendItems(s, [clickItem(), networkItem(), consoleItem()], ORIGIN, T0);
    addRedactions(s, { email: 2, "query_param:token": 1 });
    expect(summarize(s, T0)).toMatchObject({ state: "recording", events: 3, network: 1, console: 1, redactions: 3, expires_in_s: 3600 });
  });
});

describe("FT-07 capture never records non-allowlisted origins", () => {
  it("drops items sent from frames or pages outside the allowlist", () => {
    const s = newSession();
    expect(appendItems(s, [clickItem(), clickItem()], "https://evil.other.test", T0)).toMatchObject({ accepted: 0, reason: "origin_not_allowlisted" });
    expect(appendItems(s, [clickItem()], null, T0).accepted).toBe(0);
    expect(s.events).toHaveLength(0);
    expect(s.dropped.out_of_scope).toBe(3);
  });

  it("normalizes origins and rejects non-http pages", () => {
    expect(originOf("https://app.example.test:443/x?y#z")).toBe(ORIGIN);
    expect(originOf("http://localhost:3000/")).toBe("http://localhost:3000");
    expect(originOf("file:///etc/passwd")).toBeNull();
    expect(originOf("chrome://settings")).toBeNull();
    expect(originOf(undefined)).toBeNull();
  });

  it("sanitizes drafts from content scripts (closed event types, bounded fields)", () => {
    expect(sanitizeDraft({ type: "keystroke", relative_ms: 1 })).toBeNull();
    expect(sanitizeDraft("x")).toBeNull();
    const d = sanitizeDraft({
      type: "click",
      relative_ms: -5,
      locator_candidates: ["a".repeat(500), 3, "b", "c", "d", "e", "f"],
      status: 99999,
      method: "GETGETGETGETGET",
      artifact_refs: ["sha256:forged"],
    })!;
    expect(d.relative_ms).toBe(0);
    expect(d.locator_candidates).toHaveLength(LIMITS.locatorCandidates);
    expect(d.locator_candidates[0]!.length).toBeLessThanOrEqual(LIMITS.locatorChars);
    expect(d.status).toBe(999);
    expect(d.method!.length).toBeLessThanOrEqual(10);
    expect(d.artifact_refs).toEqual([]); // only the background links artifacts
  });

  it("does not let content scripts forge artifact-linked event types", () => {
    const s = newSession();
    appendItems(s, [{ kind: "event", event: { ...clickItem().event, type: "network" } }], ORIGIN, T0);
    expect(s.events).toHaveLength(0);
  });

  it("sanitizes redaction counter names and ignores bogus counts", () => {
    const s = newSession();
    addRedactions(s, { "a b<script>": 2, neg: -1, nan: Number.NaN, ok: 1.7 });
    expect(s.redactions).toEqual({ a_b_script_: 2, ok: 1 });
  });
});

describe("FP-08 bounded buffer", () => {
  it("counts overflow instead of growing without bound", () => {
    const s = newSession();
    s.events = Array.from({ length: LIMITS.events }, (_, i) => ({ ...clickItem().event, event_id: `x${i}` }));
    appendItems(s, [clickItem(), networkItem()], ORIGIN, T0);
    expect(s.events).toHaveLength(LIMITS.events);
    expect(s.dropped.events).toBe(2);
    expect(addMarker(s, T0, "marker")).toBeNull();
  });

  it("limits screenshots, DOM snapshots and total artifact bytes", () => {
    const s = newSession();
    for (let i = 1; i <= LIMITS.screenshots; i++) expect(addArtifact(s, artifact("screenshot", 10, i), T0)).toBeNull();
    expect(addArtifact(s, artifact("screenshot", 10, 99), T0)).toMatch(/limit of 5 screenshots/);
    expect(canAddArtifact(s, "dom_snapshot", LIMITS.artifactBytes)).toMatch(/buffer is full/);
    expect(s.dropped.artifacts).toBe(1);
    expect(s.events.filter((e) => e.type === "screenshot")).toHaveLength(LIMITS.screenshots);
    expect(s.events[0]!.artifact_refs[0]).toBe(`sha256:${"1".padStart(64, "0")}`);
  });
});
