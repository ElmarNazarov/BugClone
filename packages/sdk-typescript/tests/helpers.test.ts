/** Pagination, list pages, polling helpers, uploads, downloads, links and query encoding. */
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  ApprovalRequiredError,
  ConflictError,
  FIX_PROPOSAL_FINAL_STATUSES,
  ValidationFailedError,
  WaitTimeoutError,
  listPage,
  resolveLink,
} from "../src/index.js";
import { BASE, FakeFetch, P, json, makeClient, sleeps } from "./helpers.js";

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

describe("list pages", () => {
  it("[FR-40] [T-23] a ListPage is an array with a non-enumerable next_cursor", async () => {
    const page = listPage([1, 2], "n2");
    expect(Array.isArray(page)).toBe(true);
    expect([...page]).toEqual([1, 2]);
    expect(page.items).toEqual([1, 2]);
    expect(page.next_cursor).toBe("n2");
    expect(JSON.stringify(page)).toBe("[1,2]");
    expect(Object.keys(page)).toEqual(["0", "1"]);
  });

  it("[FR-40] [T-23] paginate walks ListPage methods (run events by sequence)", async () => {
    const fake = new FakeFetch();
    const route = fake.on(
      "GET",
      "/api/v1/runs/r1/events",
      json({ items: [P.event(1), P.event(2)], next_cursor: "2" }),
      json({ items: [P.event(3)], next_cursor: null }),
    );
    const client = makeClient(fake);
    const seqs: number[] = [];
    for await (const event of client.paginate((cursor) => client.listRunEvents("r1", { limit: 2, cursor }))) {
      seqs.push(event.seq);
    }
    expect(seqs).toEqual([1, 2, 3]);
    expect(route.calls.map((c) => [c.url.searchParams.get("after"), c.url.searchParams.get("limit")])).toEqual([
      ["0", "2"],
      ["2", "2"],
    ]);
  });

  it("[FR-39] listRunEvents validates the limit (1..1000) and the sequence cursor", async () => {
    const client = makeClient(new FakeFetch());
    await expect(client.listRunEvents("r1", { limit: 1001 })).rejects.toBeInstanceOf(ValidationFailedError);
    await expect(client.listRunEvents("r1", { limit: 0 })).rejects.toBeInstanceOf(ValidationFailedError);
    await expect(client.listRunEvents("r1", { cursor: "abc" })).rejects.toThrow(/sequence number/u);
  });

  it("[FR-40] [T-21] listCaseApprovals filters a page client-side (the route has no status filter)", async () => {
    const fake = new FakeFetch();
    const approved = { ...P.approval, id: "ap2", status: "APPROVED" };
    const route = fake.on(
      "GET",
      "/api/v1/cases/c1/approvals",
      json({ items: [P.approval, approved], next_cursor: "k" }),
    );
    const page = await makeClient(fake).listCaseApprovals("c1", { status: "APPROVED", limit: 2 });
    expect(page.map((approval) => approval.id)).toEqual(["ap2"]);
    expect(page.next_cursor).toBe("k");
    expect(route.calls[0]!.url.searchParams.has("status")).toBe(false);
  });
});

describe("typed waits", () => {
  it("[FR-40] [T-21] WaitTimeoutError names the resource, its id, the timeout and the last status", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", json({ ...P.run, status: "SEARCHING" }));
    const client = makeClient(fake, { sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)) });
    const error = (await client.waitForRun("r1", { timeoutMs: 40, pollIntervalMs: 10 }).catch((e: unknown) => e)) as
      WaitTimeoutError | undefined;
    expect(error).toBeInstanceOf(WaitTimeoutError);
    expect([error!.resource, error!.resourceId, error!.timeoutMs, error!.lastStatus]).toEqual([
      "run",
      "r1",
      40,
      "SEARCHING",
    ]);
    expect((error!.last as { id: string }).id).toBe("r1");
    expect(error!.message).toBe("timed out after 0.04s waiting for run r1 (last status SEARCHING)");
    await expect(client.waitForRun("r1", { timeoutMs: -1 })).rejects.toBeInstanceOf(ValidationFailedError);
  });

  it("[FP-13] [FR-33] waitForExperiment stops at a terminal experiment", async () => {
    const fake = new FakeFetch();
    const queued = { id: "e1", case_id: "c1", status: "QUEUED", created_at: P.run.created_at };
    fake.on("GET", "/api/v1/experiments/e1", json(queued), json({ ...queued, status: "COMPLETED" }));
    expect((await makeClient(fake).waitForExperiment("e1", { pollIntervalMs: 5 })).status).toBe("COMPLETED");
    expect(sleeps).toEqual([5]);
  });

  it("[FP-17] [FR-34] waitForFixProposal stops when the proposal leaves PENDING", async () => {
    const fake = new FakeFetch();
    const pending = { id: "fp1", case_id: "c1", run_id: "r1", status: "PENDING" };
    fake.on(
      "GET",
      "/api/v1/fix-proposals/fp1",
      json(pending),
      json({ ...pending, status: "NEEDS_INPUT", rationale: "needs the discount rule" }),
    );
    const done = await makeClient(fake).waitForFixProposal("fp1");
    expect(done.status).toBe("NEEDS_INPUT");
    expect(FIX_PROPOSAL_FINAL_STATUSES).toContain(done.status);
    expect(sleeps).toEqual([2000]);
  });
});

describe("links and previews", () => {
  it("[NFR-25] [T-25] resolveLink makes server-relative links absolute and refuses other origins", () => {
    expect(resolveLink(BASE, "/api/v1/artifacts/a1/download?token=x")).toBe(
      `${BASE}/api/v1/artifacts/a1/download?token=x`,
    );
    expect(resolveLink("https://bc.example.test/base", "/api/v1/x")).toBe("https://bc.example.test/base/api/v1/x");
    expect(resolveLink(BASE, `${BASE}/api/v1/x`)).toBe(`${BASE}/api/v1/x`);
    expect(() => resolveLink(BASE, "https://evil.example/steal")).toThrow(/another origin/u);
    expect(() => resolveLink(BASE, "//evil.example/steal")).toThrow(/another origin/u);
    expect(() => resolveLink(BASE, "api/v1/x")).toThrow(ValidationFailedError);
  });

  it("[NFR-25] [FR-40] createDownloadLink returns an absolute same-origin URL", async () => {
    const fake = new FakeFetch();
    fake.on("POST", "/api/v1/artifacts/a1/download-link", link());
    const resolved = await makeClient(fake).createDownloadLink("a1");
    expect(resolved.url).toBe(`${BASE}/api/v1/artifacts/a1/download?token=tok`);
    fake.on("POST", "/api/v1/artifacts/a1/download-link", link("https://evil.example/steal"));
    await expect(makeClient(fake).createDownloadLink("a1")).rejects.toThrow(/another origin/u);
  });

  it("[FR-40] downloadArtifactPrefix stops reading at the cap and never fails on larger artifacts", async () => {
    const encoder = new TextEncoder();
    let pulls = 0;
    const body = (): ReadableStream<Uint8Array> =>
      new ReadableStream({
        pull(controller) {
          pulls += 1;
          if (pulls === 1) controller.enqueue(encoder.encode("synthetic "));
          else if (pulls === 2) controller.enqueue(encoder.encode("log line\n"));
          else controller.error(new Error("read past the cap"));
        },
      });
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/artifacts/a1/download", () => new Response(body()));
    const client = makeClient(fake);
    const head = await client.downloadArtifactPrefix("a1", 9, { token: "t" });
    expect([new TextDecoder().decode(head.data), head.truncated]).toEqual(["synthetic", true]);
    // The stream may buffer one chunk ahead, but reading stops at the cap: the erroring third pull never runs.
    expect(pulls).toBeLessThanOrEqual(2);
    pulls = 0;
    fake.on("GET", "/api/v1/artifacts/a1/download", new Response("short"));
    const whole = await client.downloadArtifactPrefix("a1", 100, { token: "t" });
    expect([new TextDecoder().decode(whole.data), whole.truncated]).toEqual(["short", false]);
    await expect(client.downloadArtifactPrefix("a1", -1)).rejects.toBeInstanceOf(ValidationFailedError);
  });
});

describe("visual comparison options", () => {
  it("[FR-16] masks are sent as repeated parameters; bad masks and thresholds are refused", async () => {
    const fake = new FakeFetch();
    const route = fake.on("GET", "/api/v1/cases/c1/visual-comparison", json({ case_id: "c1", conclusion: "SAME" }));
    const client = makeClient(fake);
    await client.getVisualComparison("c1", { masks: [[0, 0, 0.25, 0.5], "0.5,0.5,1,1"], threshold: 0 });
    expect(route.calls[0]!.url.searchParams.getAll("mask")).toEqual(["0,0,0.25,0.5", "0.5,0.5,1,1"]);
    expect(route.calls[0]!.url.searchParams.get("threshold")).toBe("0");
    await client.getVisualComparison("c1");
    expect([...route.calls[1]!.url.searchParams.keys()]).toEqual([]);
    await expect(client.getVisualComparison("c1", { threshold: 256 })).rejects.toBeInstanceOf(ValidationFailedError);
    await expect(
      client.getVisualComparison("c1", { masks: [[0, 0, 1] as unknown as [number, number, number, number]] }),
    ).rejects.toThrow(/four numbers/u);
  });
});
