/** Pagination, polling helpers, uploads and downloads. */
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ApprovalRequiredError, ConflictError, ValidationFailedError, WaitTimeoutError } from "../src/index.js";
import { BASE, FakeFetch, P, json, makeClient } from "./helpers.js";

let dir: string;
beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), "bctest-sdk-"));
});
afterEach(async () => {
  await rm(dir, { recursive: true, force: true });
});

function link(url = "/api/v1/artifacts/a1/download?token=tok"): Response {
  return json({ url, expires_at: "2026-12-20T00:00:00Z" });
}

describe("paginate", () => {
  it("follows cursors and stops on repeated cursors", async () => {
    const fake = new FakeFetch();
    const second = { ...P.project, id: "p2" };
    fake.on(
      "GET",
      "/api/v1/projects",
      json({ items: [P.project], next_cursor: "n1" }),
      json({ items: [second], next_cursor: "n1" }),
    );
    const client = makeClient(fake);
    const ids: string[] = [];
    for await (const project of client.paginate((cursor) => client.listProjects(cursor ? { cursor } : {}))) {
      ids.push(project.id);
    }
    expect(ids).toEqual(["p1", "p2"]);
    expect(fake.calls.map((c) => c.url.searchParams.get("cursor"))).toEqual([null, "n1"]);
  });
});

describe("polling helpers", () => {
  it("waitForRun stops at a terminal state", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/runs/r1",
      json({ ...P.run, status: "SEARCHING", next_poll_seconds: 4 }),
      json({ ...P.run, status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" }),
    );
    const client = makeClient(fake);
    const run = await client.waitForRun("r1");
    expect(run.verdict).toBe("VERIFIED_REPRODUCTION");
  });

  it("waitForRun honours stopOn", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "WAITING_APPROVAL", pending_approval_id: "ap1" }));
    const run = await makeClient(fake).waitForRun("r1", { stopOn: (r) => Boolean(r.pending_approval_id) });
    expect(run.status).toBe("WAITING_APPROVAL");
  });

  it("waitForRun times out with WaitTimeoutError", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "SEARCHING" }));
    const client = makeClient(fake, { sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)) });
    await expect(client.waitForRun("r1", { timeoutMs: 60, pollIntervalMs: 10 })).rejects.toBeInstanceOf(
      WaitTimeoutError,
    );
  });

  it("waitForCapsule returns once an approval is pending", async () => {
    const fake = new FakeFetch();
    fake.on(
      "GET",
      "/api/v1/capsules/cap1",
      json({ ...P.capsule, artifact_id: null }),
      json({ ...P.capsule, artifact_id: null, pending_approval_id: "ap1" }),
    );
    expect((await makeClient(fake).waitForCapsule("cap1")).pending_approval_id).toBe("ap1");
  });

  it("waitForCampaign returns when paused", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/discovery/campaigns/cm1", json(P.campaign), json({ ...P.campaign, status: "PAUSED" }));
    expect((await makeClient(fake).waitForCampaign("cm1")).status).toBe("PAUSED");
  });
});

describe("uploads", () => {
  it("sends multipart with role, filename and guessed media type from a file path", async () => {
    const file = join(dir, "evidence.png");
    await writeFile(file, new Uint8Array([0x89, 0x50, 0x4e, 0x47]));
    const fake = new FakeFetch();
    const route = fake.on("POST", "/api/v1/projects/p1/artifacts", json(P.artifact, 201));
    const artifact = await makeClient(fake).uploadArtifact("p1", file, { role: "screenshot" });
    expect(artifact.id).toBe("a1");
    const form = await route.calls[0]!.raw.formData();
    expect(form.get("role")).toBe("screenshot");
    const part = form.get("file") as File;
    expect(part.name).toBe("evidence.png");
    expect(part.type).toBe("image/png");
    expect(new Uint8Array(await part.arrayBuffer())).toEqual(new Uint8Array([0x89, 0x50, 0x4e, 0x47]));
    expect(route.calls[0]!.headers.get("idempotency-key")).toBeTruthy();
  });

  it("re-sends the whole body on retry", async () => {
    const fake = new FakeFetch();
    const route = fake.on(
      "POST",
      "/api/v1/projects/p1/artifacts",
      new Response(null, { status: 503 }),
      json(P.artifact, 201),
    );
    await makeClient(fake).uploadArtifact("p1", new TextEncoder().encode("log line"), {
      role: "log",
      filename: "app.log",
      mediaType: "text/plain",
    });
    expect(route.calls).toHaveLength(2);
    for (const call of route.calls) {
      const form = await call.raw.formData();
      expect(await (form.get("file") as File).text()).toBe("log line");
      expect(form.get("media_type")).toBe("text/plain");
    }
  });

  it("rejects paths that are not regular files", async () => {
    const client = makeClient(new FakeFetch());
    await expect(client.uploadArtifact("p1", dir, { role: "other" })).rejects.toBeInstanceOf(ValidationFailedError);
  });
});

describe("downloads", () => {
  it("downloads through a same-origin signed link", async () => {
    const fake = new FakeFetch();
    fake.on("POST", "/api/v1/artifacts/a1/download-link", link());
    const download = fake.on("GET", "/api/v1/artifacts/a1/download", new Response("payload"));
    const bytes = await makeClient(fake).downloadArtifact("a1");
    expect(new TextDecoder().decode(bytes)).toBe("payload");
    expect(download.calls[0]!.url.searchParams.get("token")).toBe("tok");
  });

  it("accepts absolute same-origin links and refuses other origins", async () => {
    const fake = new FakeFetch();
    fake.on("POST", "/api/v1/artifacts/a1/download-link", link(`${BASE}/api/v1/artifacts/a1/download?token=t2`));
    fake.on("GET", "/api/v1/artifacts/a1/download", new Response("ok"));
    const client = makeClient(fake);
    expect(new TextDecoder().decode(await client.downloadArtifact("a1"))).toBe("ok");
    fake.on("POST", "/api/v1/artifacts/a1/download-link", link("https://evil.example/steal"));
    await expect(client.downloadArtifact("a1")).rejects.toThrow(/another origin/u);
    expect(fake.calls.some((c) => c.url.hostname === "evil.example")).toBe(false);
  });

  it("enforces maxBytes", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/artifacts/a1/download", new Response("0123456789"));
    await expect(makeClient(fake).downloadArtifact("a1", { token: "t", maxBytes: 5 })).rejects.toThrow(/size limit/u);
  });

  it("writes to a .part file, renames, and refuses to overwrite by default", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/artifacts/a1/download", new Response("bytes"));
    const client = makeClient(fake);
    const dest = join(dir, "nested", "out.bin");
    expect(await client.downloadArtifactTo("a1", dest, { token: "t" })).toBe(dest);
    expect(await readFile(dest, "utf8")).toBe("bytes");
    await expect(client.downloadArtifactTo("a1", dest, { token: "t" })).rejects.toBeInstanceOf(ValidationFailedError);
    fake.on("GET", "/api/v1/artifacts/a1/download", new Response("0123456789"));
    await expect(client.downloadArtifactTo("a1", dest, { token: "t", overwrite: true, maxBytes: 3 })).rejects.toThrow();
    expect(await readFile(dest, "utf8")).toBe("bytes");
    expect(await readdir(join(dir, "nested"))).toEqual(["out.bin"]);
  });

  it("downloadCapsule refuses pending approvals and revoked capsules", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/capsules/cap1", json({ ...P.capsule, artifact_id: null, pending_approval_id: "ap7" }));
    const client = makeClient(fake);
    const error = await client.downloadCapsule("cap1", join(dir, "x.bcz")).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApprovalRequiredError);
    expect((error as ApprovalRequiredError).approvalId).toBe("ap7");
    fake.on("GET", "/api/v1/capsules/cap1", json({ ...P.capsule, revoked: true }));
    await expect(client.downloadCapsule("cap1", join(dir, "x.bcz"))).rejects.toBeInstanceOf(ConflictError);
    fake.on("GET", "/api/v1/capsules/cap1", json(P.capsule));
    fake.on("POST", "/api/v1/artifacts/a9/download-link", link("/api/v1/artifacts/a9/download?token=z"));
    fake.on("GET", "/api/v1/artifacts/a9/download", new Response("PK"));
    const path = await client.downloadCapsule("cap1", join(dir, "x.bcz"));
    expect(await readFile(path, "utf8")).toBe("PK");
  });
});
