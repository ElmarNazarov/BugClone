#!/usr/bin/env node
/**
 * `node dist/cli.js --plan /in/ui-plan.json --out /out/ui-result.json [--timeout-ms N]`
 * `node dist/cli.js --probe [--no-launch]`
 *
 * The result file is ALWAYS written when `--out` is known: invalid plans, missing browsers,
 * deadlines and termination signals are recorded in `infra.errors`.
 *
 * Exit codes: 0 = executed without infrastructure errors; 2 = result written with infrastructure
 * errors; 3 = the result could not be written; 64 = usage error.
 */
import { realpathSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

import { UiPlanSchema, describeIssues, type UiResult } from "./contract.js";
import { addInfraError, executePlan, newResult } from "./executor.js";
import { writeJsonAtomic, writeJsonAtomicSync } from "./io.js";
import { BROWSER_REMEDIATION, createPlaywrightLauncher, probeBrowsers, type BrowserLauncher } from "./launcher.js";
import { sanitizeErrorMessage } from "./redact.js";

export const EXIT_OK = 0;
export const EXIT_INFRA = 2;
export const EXIT_WRITE_FAILED = 3;
export const EXIT_USAGE = 64;

const MAX_PLAN_BYTES = 4 * 1024 * 1024;

export interface CliDeps {
  launcher?: BrowserLauncher;
  signal?: AbortSignal;
  stdout?: (s: string) => void;
  stderr?: (s: string) => void;
  /** Exposes the in-progress result so a signal handler can flush it. */
  onResult?: (result: UiResult, out: string) => void;
}

interface ParsedArgs {
  plan?: string;
  out?: string;
  timeoutMs: number | null;
  probe: boolean;
  launch: boolean;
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
  };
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
