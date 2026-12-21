#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * `node dist/cli.js --plan /in/ui-plan.json --out /out/ui-result.json [--timeout-ms N]`
 * `node dist/cli.js --probe [--no-launch]`
 * `node dist/cli.js --diff a.png --against b.png [--threshold 0-255] [--max-ratio 0-1] [--diff-out mask.png]`
 *
 * The result file is ALWAYS written when `--out` is known: invalid plans, missing browsers,
 * deadlines and termination signals are recorded in `infra.errors`.
 *
 * Exit codes: 0 = executed without infrastructure errors; 2 = result written with infrastructure
 * errors; 3 = the result could not be written; 64 = usage error. `--diff` prints a
 * `bugclone.screenshot-diff.v1` report and exits 0 when the images match within the tolerance,
 * 1 when they differ, and 2 when they cannot be compared (unreadable, not a PNG, different sizes).
 */
import { createHash } from "node:crypto";
import { realpathSync } from "node:fs";
import { open, readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

import { UiPlanSchema, describeIssues, type UiResult } from "./contract.js";
import { addInfraError, executePlan, newResult } from "./executor.js";
import { writeJsonAtomic, writeJsonAtomicSync } from "./io.js";
import { fontProfile } from "./engines.js";
import { BROWSER_REMEDIATION, createPlaywrightLauncher, probeBrowsers, type BrowserLauncher } from "./launcher.js";
import { diffPngs, encodePng } from "./png.js";
import { sanitizeErrorMessage } from "./redact.js";

export const EXIT_OK = 0;
export const EXIT_DIFFERENT = 1;
export const EXIT_INFRA = 2;
export const EXIT_WRITE_FAILED = 3;
export const EXIT_USAGE = 64;

const MAX_PLAN_BYTES = 4 * 1024 * 1024;
const MAX_PNG_BYTES = 64 * 1024 * 1024;
export const DIFF_SCHEMA_VERSION = "bugclone.screenshot-diff.v1";

export interface CliDeps {
  launcher?: BrowserLauncher;
  signal?: AbortSignal;
  stdout?: (s: string) => void;
  stderr?: (s: string) => void;
  /** Exposes the in-progress result so a signal handler can flush it. */
  onResult?: (result: UiResult, out: string) => void;
}

interface DiffArgs {
  baseline: string;
  candidate: string;
  threshold: number;
  maxRatio: number;
  maskOut: string | null;
}

interface ParsedArgs {
  plan?: string;
  out?: string;
  timeoutMs: number | null;
  probe: boolean;
  launch: boolean;
  diff: DiffArgs | null;
}

function parseDiff(values: Record<string, string | boolean | undefined>): DiffArgs | null {
  const baseline = values.diff;
  const candidate = values.against;
  if (baseline === undefined && candidate === undefined) {
    for (const flag of ["threshold", "max-ratio", "diff-out"]) {
      if (values[flag] !== undefined) throw new Error(`--${flag} needs --diff and --against`);
    }
    return null;
  }
  if (typeof baseline !== "string" || typeof candidate !== "string") {
    throw new Error("--diff and --against are both required to compare screenshots");
  }
  const threshold = values.threshold === undefined ? 0 : Number(values.threshold);
  if (!Number.isInteger(threshold) || threshold < 0 || threshold > 255) {
    throw new Error("--threshold must be an integer between 0 and 255");
  }
  const maxRatio = values["max-ratio"] === undefined ? 0 : Number(values["max-ratio"]);
  if (!Number.isFinite(maxRatio) || maxRatio < 0 || maxRatio > 1) {
    throw new Error("--max-ratio must be a number between 0 and 1");
  }
  const maskOut = typeof values["diff-out"] === "string" ? values["diff-out"] : null;
  return { baseline, candidate, threshold, maxRatio, maskOut };
}

function parse(argv: string[]): ParsedArgs {
  const { values } = parseArgs({
    args: argv,
    options: {
      plan: { type: "string" },
      out: { type: "string" },
      "timeout-ms": { type: "string" },
      probe: { type: "boolean", default: false },
      "no-launch": { type: "boolean", default: false },
      diff: { type: "string" },
      against: { type: "string" },
      threshold: { type: "string" },
      "max-ratio": { type: "string" },
      "diff-out": { type: "string" },
    },
    strict: true,
    allowPositionals: false,
  });
  let timeoutMs: number | null = null;
  if (values["timeout-ms"] !== undefined) {
    const n = Number(values["timeout-ms"]);
    if (!Number.isInteger(n) || n < 1000 || n > 3_600_000) {
      throw new Error("--timeout-ms must be an integer between 1000 and 3600000");
    }
    timeoutMs = n;
  }
  return {
    plan: values.plan,
    out: values.out,
    timeoutMs,
    probe: values.probe ?? false,
    launch: !(values["no-launch"] ?? false),
    diff: parseDiff(values),
  };
}

/** Type and size are checked on the open handle that is then read, so the path cannot be swapped in between. */
async function readPng(file: string): Promise<Uint8Array> {
  const handle = await open(file, "r");
  try {
    const info = await handle.stat();
    if (!info.isFile()) throw new Error("not a regular file");
    if (info.size > MAX_PNG_BYTES) throw new Error(`file exceeds ${MAX_PNG_BYTES} bytes`);
    const buffer = new Uint8Array(info.size);
    let length = 0;
    while (length < buffer.length) {
      const { bytesRead } = await handle.read(buffer, length, buffer.length - length, length);
      if (bytesRead === 0) break;
      length += bytesRead;
    }
    return buffer.subarray(0, length);
  } finally {
    await handle.close();
  }
}

/** `--diff`: compare two screenshots; the report never contains pixel data, only counts. */
export async function runDiff(args: DiffArgs, stdout: (s: string) => void, stderr: (s: string) => void): Promise<number> {
  const inputs: Uint8Array[] = [];
  for (const [label, file] of [
    ["--diff", args.baseline],
    ["--against", args.candidate],
  ] as const) {
    try {
      inputs.push(await readPng(file));
    } catch (err) {
      stderr(`bugclone-browser-runner: cannot read ${label} image: ${sanitizeErrorMessage(err)}\n`);
      return EXIT_INFRA;
    }
  }
  const [a, b] = inputs as [Uint8Array, Uint8Array];
  const { diff, mask } = diffPngs(a, b, args.threshold);
  let maskWritten: string | null = null;
  if (args.maskOut && mask) {
    try {
      await writeFile(args.maskOut, encodePng(mask));
      maskWritten = args.maskOut;
    } catch (err) {
      stderr(`bugclone-browser-runner: cannot write the diff mask: ${sanitizeErrorMessage(err)}\n`);
      return EXIT_INFRA;
    }
  }
  const sha = (data: Uint8Array): string => `sha256:${createHash("sha256").update(data).digest("hex")}`;
  const within = diff.comparable && diff.ratio <= args.maxRatio;
  const report = {
    schema_version: DIFF_SCHEMA_VERSION,
    baseline: { sha256: sha(a) },
    candidate: { sha256: sha(b) },
    ...diff,
    max_ratio: args.maxRatio,
    within_tolerance: within,
    mask: maskWritten,
    font_profile: fontProfile(),
  };
  stdout(JSON.stringify(report, null, 2) + "\n");
  if (!diff.comparable) return EXIT_INFRA;
  return within ? EXIT_OK : EXIT_DIFFERENT;
}

async function loadPlanText(file: string): Promise<string> {
  const buf = await readFile(file);
  if (buf.byteLength > MAX_PLAN_BYTES) {
    throw new Error(`plan exceeds ${MAX_PLAN_BYTES} bytes`);
  }
  return buf.toString("utf8").replace(/^﻿/, "");
}

async function writeResult(out: string, result: UiResult, stderr: (s: string) => void): Promise<boolean> {
  try {
    await writeJsonAtomic(out, result);
    return true;
  } catch (err) {
    stderr(`bugclone-browser-runner: cannot write result: ${sanitizeErrorMessage(err)}\n`);
    return false;
  }
}

export async function main(argv: string[], deps: CliDeps = {}): Promise<number> {
  const stdout = deps.stdout ?? ((s: string) => void process.stdout.write(s));
  const stderr = deps.stderr ?? ((s: string) => void process.stderr.write(s));
  let args: ParsedArgs;
  try {
    args = parse(argv);
  } catch (err) {
    stderr(`bugclone-browser-runner: ${sanitizeErrorMessage(err)}\n`);
    return EXIT_USAGE;
  }
  if (args.diff) {
    return runDiff(args.diff, stdout, stderr);
  }
  if (args.probe) {
    const report = await probeBrowsers({ launch: args.launch });
    stdout(JSON.stringify(report, null, 2) + "\n");
    return report.browsers.some((b) => b.available) ? EXIT_OK : EXIT_INFRA;
  }
  if (!args.out) {
    stderr("bugclone-browser-runner: --out is required\n");
    return EXIT_USAGE;
  }
  const out = args.out;
  const result = newResult();
  deps.onResult?.(result, out);
  if (!args.plan) {
    addInfraError(result, "plan_invalid: --plan is required");
    return (await writeResult(out, result, stderr)) ? EXIT_INFRA : EXIT_WRITE_FAILED;
  }

  let raw: unknown;
  try {
    raw = JSON.parse(await loadPlanText(args.plan));
  } catch (err) {
    addInfraError(result, `plan_invalid: cannot read plan: ${sanitizeErrorMessage(err)}`);
    result.infra.browser_available = false;
    return (await writeResult(out, result, stderr)) ? EXIT_INFRA : EXIT_WRITE_FAILED;
  }
  const parsed = UiPlanSchema.safeParse(raw);
  if (!parsed.success) {
    addInfraError(result, `plan_invalid: ${describeIssues(parsed.error)}`);
    result.infra.browser_available = false;
    return (await writeResult(out, result, stderr)) ? EXIT_INFRA : EXIT_WRITE_FAILED;
  }

  try {
    await executePlan(parsed.data, {
      launcher: deps.launcher ?? createPlaywrightLauncher(),
      deadlineMs: args.timeoutMs,
      signal: deps.signal,
      result,
    });
  } catch (err) {
    addInfraError(result, `runner_internal_error: ${sanitizeErrorMessage(err)}; remediation: ${BROWSER_REMEDIATION}`);
  }
  const written = await writeResult(out, result, stderr);
  if (!written) return EXIT_WRITE_FAILED;
  stderr(
    `bugclone-browser-runner: ${result.observations.length} observations, ${result.screenshots.length} screenshots, ` +
      `${result.infra.errors.length} infrastructure errors\n`,
  );
  return result.infra.errors.length ? EXIT_INFRA : EXIT_OK;
}

/** Process entry: installs signal handlers that flush a partial result before exiting. */
async function entry(): Promise<void> {
  const controller = new AbortController();
  let current: { result: UiResult; out: string } | null = null;
  const onSignal = (sig: NodeJS.Signals): void => {
    if (controller.signal.aborted) return;
    controller.abort();
    // Graceful path: the executor stops at the next step boundary and writes the result. If it
    // cannot finish quickly, flush whatever is available synchronously.
    setTimeout(() => {
      if (current) {
        addInfraError(current.result, `cancelled: terminated by ${sig} before the run completed`);
        current.result.finished_at = new Date().toISOString();
        try {
          writeJsonAtomicSync(current.out, current.result);
        } catch {
          process.exit(EXIT_WRITE_FAILED);
        }
      }
      process.exit(EXIT_INFRA);
    }, 5_000).unref();
  };
  process.on("SIGTERM", onSignal);
  process.on("SIGINT", onSignal);
  const code = await main(process.argv.slice(2), {
    signal: controller.signal,
    onResult: (result, out) => {
      current = { result, out };
    },
  });
  process.exitCode = code;
}

const invokedDirectly = (() => {
  const argv1 = process.argv[1];
  if (!argv1) return false;
  try {
    return import.meta.url === pathToFileURL(realpathSync(argv1)).href;
  } catch {
    return false;
  }
})();

if (invokedDirectly) {
  entry().catch((err: unknown) => {
    process.stderr.write(`bugclone-browser-runner: fatal: ${sanitizeErrorMessage(err)}\n`);
    process.exitCode = EXIT_WRITE_FAILED;
  });
}
