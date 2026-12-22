// SPDX-License-Identifier: Apache-2.0
/** Configuration from the environment and the generated contract types. */
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  BugCloneClient,
  ERROR_CODES,
  isLoopbackHost,
  resolveApiUrl,
  resolveLink,
  resolveToken,
  type ErrorEnvelope,
  type MeOut,
  type Page,
  type RunOut,
  type WebhookAck,
} from "../src/index.js";
import { render } from "../scripts/generate-types.mjs";
import { FakeFetch, P, json } from "./helpers.js";

const KEYS = ["BUGCLONE_TOKEN", "BUGCLONE_HOME", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP"] as const;
let saved: Record<string, string | undefined>;
let dir: string;

beforeEach(async () => {
  saved = Object.fromEntries(KEYS.map((k) => [k, process.env[k]]));
  for (const key of KEYS) delete process.env[key];
  dir = await mkdtemp(join(tmpdir(), "bctest-sdk-"));
});
afterEach(async () => {
  for (const key of KEYS) {
    if (saved[key] === undefined) delete process.env[key];
    else process.env[key] = saved[key];
  }
  await rm(dir, { recursive: true, force: true });
});

describe("resolveApiUrl", () => {
  it("defaults, strips the API prefix and trailing slashes", () => {
    expect(resolveApiUrl()).toBe("http://127.0.0.1:7460");
    expect(resolveApiUrl("https://bugclone.example.com/api/v1/")).toBe("https://bugclone.example.com");
    process.env["BUGCLONE_API_URL"] = "http://localhost:9999";
    expect(resolveApiUrl()).toBe("http://localhost:9999");
  });

  it("[TH-09] strips long runs of trailing slashes in linear time", () => {
    const slashes = "/".repeat(200_000);
    const started = performance.now();
    expect(resolveApiUrl(`https://bugclone.example.com${slashes}`)).toBe("https://bugclone.example.com");
    expect(() => resolveApiUrl(`https://bugclone.example.com${slashes}x?`)).toThrow();
    expect(resolveLink(`https://bugclone.example.com${slashes}`, "/api/v1/x")).toBe(
      "https://bugclone.example.com/api/v1/x",
    );
    expect(performance.now() - started).toBeLessThan(1000);
  });

  it.each(["ftp://x", "not a url", "https://user:pw@h.example", "https://h.example/?q=1", "https://h.example/#f"])(
    "rejects %s",
    (url) => {
      expect(() => resolveApiUrl(url)).toThrow();
    },
  );
});

describe("resolveToken", () => {
  it("prefers explicit, then BUGCLONE_TOKEN, then {BUGCLONE_HOME}/token", async () => {
    await writeFile(join(dir, "token"), "from-file\n", "utf8");
    process.env["BUGCLONE_HOME"] = dir;
    expect(await resolveToken()).toBe("from-file");
    process.env["BUGCLONE_TOKEN"] = " from-env ";
    expect(await resolveToken()).toBe("from-env");
    expect(await resolveToken("explicit")).toBe("explicit");
    expect(await resolveToken("")).toBeUndefined();
  });

  it("[FR-47] ignores oversized or missing token files and a directory named token", async () => {
    expect(await resolveToken(undefined, dir)).toBeUndefined();
    await writeFile(join(dir, "token"), "x".repeat(70 * 1024), "utf8");
    expect(await resolveToken(undefined, dir)).toBeUndefined();
    const nested = await mkdtemp(join(tmpdir(), "bc-home-"));
    try {
      await mkdir(join(nested, "token"));
      expect(await resolveToken(undefined, nested)).toBeUndefined();
    } finally {
      await rm(nested, { recursive: true, force: true });
    }
  });

  it("the client sends the token from the home directory", async () => {
    await writeFile(join(dir, "token"), "home-token", "utf8");
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/runs/r1", json(P.run));
    await new BugCloneClient({ home: dir, fetch: fake.fetch }).getRun("r1");
    expect(fake.calls[0]!.headers.get("authorization")).toBe("Bearer home-token");
  });
});

describe("transport security", () => {
  it.each([
    ["127.0.0.1", true],
    ["127.1.2.3", true],
    ["localhost", true],
    ["app.localhost", true],
    ["[::1]", true],
    ["::1", true],
    ["10.0.0.5", false],
    ["bugclone.example.com", false],
    ["127.0.0.1.example.com", false],
  ])("isLoopbackHost(%s) = %s", (host, expected) => {
    expect(isLoopbackHost(host)).toBe(expected);
  });

  it("BUGCLONE_ALLOW_INSECURE_HTTP permits plain HTTP to private hosts", () => {
    const fetch = new FakeFetch().fetch;
    expect(() => new BugCloneClient({ baseUrl: "http://api:7460", token: "x", fetch })).toThrow(/plain HTTP/u);
    process.env["BUGCLONE_ALLOW_INSECURE_HTTP"] = "1";
    expect(new BugCloneClient({ baseUrl: "http://api:7460", token: "x", fetch }).baseUrl).toBe("http://api:7460");
  });
});

describe("generated contract types", () => {
  it("src/generated/api-types.ts matches /schemas (run `generate:types` after schema changes)", async () => {
    const committed = await readFile(new URL("../src/generated/api-types.ts", import.meta.url), "utf8");
    expect(await render()).toBe(committed);
  });

  it("generated types describe API payloads", () => {
    const run: RunOut = {
      id: "r1",
      case_id: "c1",
      project_id: "p1",
      kind: "reproduce",
      status: "COMPLETED",
      workflow_id: "wf",
      created_by: "u1",
      created_at: "2026-12-20T00:00:00Z",
      verdict: "VERIFIED_REPRODUCTION",
    };
    expect(run.status).toBe("COMPLETED");
  });

  it("ERROR_CODES lists exactly the ErrorCode values published in /schemas/api", async () => {
    const schema = JSON.parse(
      await readFile(new URL("../../../schemas/api/ErrorCode.json", import.meta.url), "utf8"),
    ) as { enum: string[] };
    expect([...ERROR_CODES]).toEqual(schema.enum);
  });

  it("shared wire contracts come from the published schemas", () => {
    const envelope: ErrorEnvelope = { error: { code: "UNSUPPORTED_CONSTRAINT", message: "cycle", request_id: "r" } };
    const me: MeOut = {
      id: "u1",
      kind: "user",
      subject: "local",
      display_name: "Local",
      project_roles: { p1: "owner" },
      token_scopes: ["case:read"],
      token_project_ids: null,
      is_bootstrap_admin: true,
      auth_method: "token",
    };
    const page: Page<RunOut> = { items: [], next_cursor: null };
    const ack: WebhookAck = { status: "duplicate", delivery_id: "d-1" };
    expect([envelope.error.code, me.project_roles?.p1, page.items.length, ack.status]).toEqual([
      "UNSUPPORTED_CONSTRAINT",
      "owner",
      0,
      "duplicate",
    ]);
  });
});
