// SPDX-License-Identifier: Apache-2.0
/**
 * Client behaviour added with contracts 0.11 (wave 4): signature checks of stored capsules, the
 * reproduction hand-off, typed experiments, evidence conflicts, the visual laboratory and run resume.
 * Fetch doubles only; synthetic data.
 */
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  ConflictError,
  InvalidResponseError,
  NotFoundError,
  ValidationFailedError,
  type ExperimentCreate,
  type FindingReproduceOut,
  type SigningKeyOut,
  type WithOptionalKey,
} from "../src/index.js";
import { FakeFetch, P, envelope, json, makeClient } from "./helpers.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const fixture = JSON.parse(await readFile(join(HERE, "fixtures", "signed-capsule.json"), "utf8")) as {
  key: SigningKeyOut;
  manifest_hash: string;
  manifest_json: string;
};
const finding = {
  id: "f1",
  campaign_id: "cm1",
  fingerprint: "fp",
  status: "CANDIDATE",
  expected: "a",
  actual: "b",
  occurrence_count: 1,
  confidence: "verified",
  case_id: "c9",
};

function rawJson(text: string, status = 200): Response {
  return new Response(text, { status, headers: { "content-type": "application/json" } });
}

describe("stored capsule signatures", () => {
  it("[TH-12] [FR-36] verifyCapsuleSignature hashes the served manifest text and fetches the key once", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/capsules/cap1", json({ ...P.capsule, manifest_hash: fixture.manifest_hash }));
    fake.on(
      "GET",
      "/api/v1/capsules/cap1/manifest",
      rawJson(`{"manifest_hash": "${fixture.manifest_hash}", "manifest": ${fixture.manifest_json}}`),
    );
    const keyRoute = fake.on("GET", "/api/v1/capsules/signing-key", json(fixture.key));
    const client = makeClient(fake);
    const check = await client.verifyCapsuleSignature("cap1");
    expect([check.valid, check.reason, check.manifestHash]).toEqual([true, "verified", fixture.manifest_hash]);
    expect(keyRoute.calls).toHaveLength(1);
    const pinned = await client.verifyCapsuleSignature("cap1", { key: fixture.key });
    expect(pinned.valid).toBe(true);
    expect(keyRoute.calls).toHaveLength(1);
  });

  it("[TH-12] a capsule whose recorded hash differs is a hash mismatch, a bad envelope is refused", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/capsules/cap1", json({ ...P.capsule, manifest_hash: `sha256:${"0".repeat(64)}` }));
    fake.on("GET", "/api/v1/capsules/cap1/manifest", rawJson(`{"manifest": ${fixture.manifest_json}}`));
    const client = makeClient(fake);
    expect((await client.verifyCapsuleSignature("cap1", { key: fixture.key })).reason).toBe("hash_mismatch");
    fake.on("GET", "/api/v1/capsules/cap1/manifest", rawJson('{"manifest_hash": "sha256:00"}'));
    await expect(client.verifyCapsuleSignature("cap1", { key: fixture.key })).rejects.toBeInstanceOf(
      InvalidResponseError,
    );
    fake.on("GET", "/api/v1/capsules/signing-key", envelope("NOT_FOUND", "not found", {}, 404));
    await expect(client.getSigningKey()).rejects.toBeInstanceOf(NotFoundError);
  });
});

describe("reproduction hand-off", () => {
  it("[BD-17] [FR-40] reproduceFinding returns FindingReproduceOut and normalizes a legacy FindingOut", async () => {
    const fake = new FakeFetch();
    const handoff: FindingReproduceOut = {
      finding_id: "f1",
      case_id: "c9",
      run_id: null,
      approval_id: "ap4",
      status: "WAITING_APPROVAL",
      deduplicated: true,
      plan_id: "pl1",
      finding: finding as never,
    };
    fake.on("POST", "/api/v1/discovery/findings/f1/reproduce", json(handoff, 202), json(finding, 202));
    const client = makeClient(fake);
    expect(await client.reproduceFinding("f1")).toEqual(handoff);
    expect(await client.reproduceFinding("f1")).toEqual({
      finding_id: "f1",
      case_id: "c9",
      run_id: null,
      approval_id: null,
      plan_id: null,
      status: "QUEUED",
      deduplicated: false,
      finding,
    });
    fake.on("POST", "/api/v1/discovery/findings/f1/reproduce", json({ unexpected: true }, 202));
    await expect(client.reproduceFinding("f1")).rejects.toBeInstanceOf(InvalidResponseError);
  });
});

describe("experiments (contracts 0.11)", () => {
  const invalid: Array<[string, WithOptionalKey<ExperimentCreate>, RegExp]> = [
    [
      "fault on another kind",
      { kind: "flaky_repeat", fault: { target_service: "api", scenarios: [{ delay_ms: 5 }] } },
      /fault_injection/u,
    ],
    [
      "fault and fault_profile",
      {
        kind: "fault_injection",
        fault: { target_service: "api", scenarios: [{ delay_ms: 5 }] },
        fault_profile: { target: "api" },
      },
      /not both/u,
    ],
    ["variants on another kind", { kind: "differential", variants: ["api=shop/api:1.2"] }, /version_variant/u],
    ["no variants", { kind: "version_variant" }, /at least one variant/u],
    ["unpinned image", { kind: "version_variant", variants: ["api=shop/api"] }, /pinned/u],
    ["latest tag", { kind: "version_variant", variants: ["api=shop/api:latest"] }, /latest/u],
    ["bad digest", { kind: "version_variant", variants: ["api=shop/api@sha256:abc"] }, /digest/u],
    ["bad service", { kind: "version_variant", variants: ["API=shop/api:1"] }, /<service>=<image>/u],
    ["repeated", { kind: "version_variant", variants: ["api=shop/api:1", "api=shop/api:1"] }, /repeat/u],
    [
      "too many",
      { kind: "version_variant", variants: Array.from({ length: 9 }, (_, i) => `api=shop/api:${i}`) },
      /at most 8/u,
    ],
    ["bad revision", { kind: "differential", variant_ref: "main" }, /variant_ref must be/u],
    ["variant_ref elsewhere", { kind: "flaky_repeat", variant_ref: "source:s2" }, /only valid for differential/u],
    ["baseline_ref elsewhere", { kind: "cross_browser", baseline_ref: "source:s1" }, /baseline_ref is only/u],
    ["same refs", { kind: "differential", baseline_ref: "source:s1", variant_ref: "source:s1" }, /must differ/u],
  ];

  it.each(invalid)("[FP-14] [BD-12] [BD-13] refuses %s before any request", async (_name, body, message) => {
    const fake = new FakeFetch();
    await expect(makeClient(fake).createExperiment("c1", body)).rejects.toThrow(message);
    expect(fake.calls).toHaveLength(0);
  });

  it("[FP-14] [BD-13] sends a differential experiment with pinned revisions", async () => {
    const fake = new FakeFetch();
    const route = fake.on("POST", "/api/v1/cases/c1/experiments", json({ id: "e1", case_id: "c1", status: "QUEUED" }));
    const digest = `api=registry.example.test/shop/api@sha256:${"e".repeat(64)}`;
    const client = makeClient(fake);
    await client.createExperiment("c1", {
      kind: "differential",
      baseline_ref: "source:s1",
      variant_ref: `snapshot:sha256:${"f".repeat(64)}`,
    });
    await client.createExperiment("c1", { kind: "version_variant", variants: [digest] }, { idempotencyKey: "k-1" });
    expect(JSON.parse(route.calls[0]!.body)).toMatchObject({ baseline_ref: "source:s1", kind: "differential" });
    expect(JSON.parse(route.calls[1]!.body)).toEqual({
      kind: "version_variant",
      variants: [digest],
      idempotency_key: "k-1",
    });
  });
});

describe("conflicts, visual laboratory and run resume", () => {
  it("[FT-06] resolveConflict accepts the trust alone and refuses unknown trusts", async () => {
    const fake = new FakeFetch();
    const route = fake.on(
      "POST",
      "/api/v1/cases/c1/conflicts/cf1/resolution",
      json({
        id: "r1",
        case_id: "c1",
        conflict_id: "cf1",
        trusted: "machine",
        author: "u1",
        created_at: P.run.created_at,
      }),
    );
    const client = makeClient(fake);
    expect((await client.resolveConflict("c1", "cf1", "machine")).trusted).toBe("machine");
    const sent = JSON.parse(route.calls[0]!.body) as Record<string, unknown>;
    expect(sent).toEqual({ trusted: "machine", idempotency_key: route.calls[0]!.headers.get("idempotency-key") });
    await expect(client.resolveConflict("c1", "cf1", "gut feeling" as never)).rejects.toBeInstanceOf(
      ValidationFailedError,
    );
    expect(route.calls).toHaveLength(1);
    fake.on("GET", "/api/v1/cases/c1/analysis", json({ case_id: "c1" }));
    expect(await client.listConflicts("c1")).toEqual([]);
  });

  it("[FP-09] [FR-16] visual requests are validated locally; the server's answer is evidence only", async () => {
    const fake = new FakeFetch();
    const client = makeClient(fake);
    await expect(client.groundVisual("c1", {})).rejects.toThrow(/text or a selector/u);
    await expect(
      client.correctVisualObservation("c1", { observation_id: "ob1", action: "replace_text" }),
    ).rejects.toThrow(/needs text/u);
    await expect(client.correctVisualObservation("c1", { observation_id: "ob1", action: "set_bbox" })).rejects.toThrow(
      /bbox/u,
    );
    expect(fake.calls).toHaveLength(0);
    const overlays = fake.on("POST", "/api/v1/cases/c1/visual-timeline/overlays", json({ case_id: "c1" }));
    await client.createVisualOverlays("c1");
    const body = JSON.parse(overlays.calls[0]!.body) as Record<string, unknown>;
    expect(Object.keys(body)).toEqual(["idempotency_key"]);
    fake.on("POST", "/api/v1/cases/c1/visual-timeline/ground", json({ case_id: "c1", status: "BLOCKED", query: {} }));
    expect((await client.groundVisual("c1", { selector: "#total" })).status).toBe("BLOCKED");
  });

  it("[FR-24] [FR-39] resumeRun sends the reason, honours an explicit key and surfaces 409", async () => {
    const fake = new FakeFetch();
    const route = fake.on(
      "POST",
      "/api/v1/runs/r1/resume",
      json({ ...P.run, status: "WAITING_INPUT" }, 202),
      envelope("CONFLICT", "run is not waiting for input", {}, 409),
    );
    const client = makeClient(fake);
    await client.resumeRun("r1", { reason: "uploaded the HAR" }, { idempotencyKey: "resume-1" });
    expect(route.calls[0]!.headers.get("idempotency-key")).toBe("resume-1");
    expect(JSON.parse(route.calls[0]!.body)).toEqual({ reason: "uploaded the HAR" });
    await expect(client.resumeRun("r1")).rejects.toBeInstanceOf(ConflictError);
    expect(JSON.parse(route.calls[1]!.body)).toEqual({});
    await expect(client.resumeRun("r1", "x".repeat(501))).rejects.toBeInstanceOf(ValidationFailedError);
    expect(route.calls).toHaveLength(2);
  });
});
