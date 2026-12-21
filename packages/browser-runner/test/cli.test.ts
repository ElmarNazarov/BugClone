// SPDX-License-Identifier: Apache-2.0
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { EXIT_INFRA, EXIT_OK, EXIT_USAGE, EXIT_WRITE_FAILED, main } from "../src/cli.js";
import type { UiResult } from "../src/contract.js";
import { ensureHome } from "../src/launcher.js";
import { fakeLauncher } from "./fakes.js";

let dir: string;
const io = { stdout: () => undefined, stderr: () => undefined };

beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-cli-"));
});
afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

function readResult(file: string): UiResult {
  return JSON.parse(readFileSync(file, "utf8")) as UiResult;
}

describe("FR-23 browser-runner CLI always writes ui-result.json", () => {
  test("valid plan: exit 0 and a complete result", async () => {
    const planFile = path.join(dir, "ui-plan.json");
    const out = path.join(dir, "out", "ui-result.json");
    writeFileSync(
      planFile,
      "﻿" +
        JSON.stringify({
          base_urls: { web: "http://web:3000" },
          items: [{ phase: "actions", action_index: 0, action: { steps: [{ action: "goto", url: "/" }] } }],
          artifacts_dir: path.join(dir, "out", "artifacts"),
        }),
    );
    const launcher = fakeLauncher({ setup: () => undefined });
    const code = await main(["--plan", planFile, "--out", out], { launcher, ...io });
    expect(code).toBe(EXIT_OK);
    const result = readResult(out);
    expect(result.schema_version).toBe("bugclone.ui-result.v1");
    expect(result.observations).toHaveLength(1);
    expect(result.infra).toMatchObject({ browser_available: true, errors: [] });
    expect(Array.isArray(result.screenshots)).toBe(true);
  });

  test("unparseable plan: result written with plan_invalid, exit 2", async () => {
    const planFile = path.join(dir, "ui-plan.json");
    const out = path.join(dir, "ui-result.json");
    writeFileSync(planFile, "{not json");
    const code = await main(["--plan", planFile, "--out", out], { launcher: fakeLauncher(), ...io });
    expect(code).toBe(EXIT_INFRA);
    const result = readResult(out);
    expect(result.infra.errors[0]).toMatch(/^plan_invalid: cannot read plan:/);
    expect(result.infra.browser_available).toBe(false);
    expect(result.observations).toEqual([]);
  });

  test("schema-invalid plan: issues summarized without values", async () => {
    const planFile = path.join(dir, "ui-plan.json");
    const out = path.join(dir, "ui-result.json");
    writeFileSync(
      planFile,
      JSON.stringify({
        base_urls: { web: "http://web:3000" },
        items: [{ phase: "actions", action_index: 0, action: { steps: [{ action: "goto", url: "https://evil.example/steal" }] } }],
      }),
    );
    const code = await main(["--plan", planFile, "--out", out], { launcher: fakeLauncher(), ...io });
    expect(code).toBe(EXIT_INFRA);
    const err = readResult(out).infra.errors[0]!;
    expect(err).toContain("items.0.action.steps.0.url");
    expect(err).not.toContain("evil.example");
  });

  test("missing plan file and missing --plan still produce a result", async () => {
    const out = path.join(dir, "ui-result.json");
    expect(await main(["--plan", path.join(dir, "absent.json"), "--out", out], { launcher: fakeLauncher(), ...io })).toBe(EXIT_INFRA);
    expect(readResult(out).infra.errors[0]).toMatch(/^plan_invalid:/);
    expect(await main(["--out", out], { launcher: fakeLauncher(), ...io })).toBe(EXIT_INFRA);
    expect(readResult(out).infra.errors[0]).toBe("plan_invalid: --plan is required");
  });

  test("browser unavailable: exit 2, result written", async () => {
    const planFile = path.join(dir, "ui-plan.json");
    const out = path.join(dir, "ui-result.json");
    writeFileSync(
      planFile,
      JSON.stringify({
        base_urls: { web: "http://web:3000" },
        items: [{ phase: "observe", action_index: 3, action: { browser: "webkit", steps: [{ action: "goto", url: "/" }] } }],
        artifacts_dir: dir,
      }),
    );
    const code = await main(["--plan", planFile, "--out", out], { launcher: fakeLauncher({ unavailable: ["webkit"] }), ...io });
    expect(code).toBe(EXIT_INFRA);
    const result = readResult(out);
    expect(result.infra.browser_available).toBe(false);
    expect(result.observations[0]).toMatchObject({ phase: "observe", action_index: 3, ok: false });
  });

  test("usage errors", async () => {
    expect(await main(["--plan", "x"], { launcher: fakeLauncher(), ...io })).toBe(EXIT_USAGE);
    expect(await main(["--bogus"], { launcher: fakeLauncher(), ...io })).toBe(EXIT_USAGE);
    expect(await main(["--out", "x", "--timeout-ms", "5"], { launcher: fakeLauncher(), ...io })).toBe(EXIT_USAGE);
  });

  test("unwritable output location: exit 3", async () => {
    const blocker = path.join(dir, "file");
    writeFileSync(blocker, "x");
    const code = await main(["--out", path.join(blocker, "sub", "ui-result.json")], { launcher: fakeLauncher(), ...io });
    expect(code).toBe(EXIT_WRITE_FAILED);
  });
});

describe("FR-23 the image HOME lives on an empty tmpfs", () => {
  test("ensureHome creates a missing HOME and leaves an existing one alone", async () => {
    const home = path.join(dir, "tmp", "bugclone");
    await ensureHome(home);
    expect(existsSync(home)).toBe(true);
    await ensureHome(home);
    await ensureHome(undefined);
    expect(existsSync(home)).toBe(true);
  });
});
