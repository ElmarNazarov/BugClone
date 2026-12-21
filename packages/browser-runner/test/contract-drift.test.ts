// SPDX-License-Identifier: Apache-2.0
/**
 * Contract drift check: the TypeScript mirrors must match the JSON schemas exported from
 * `bugclone_domain` (/schemas). Fails loudly when a domain field is added, removed or renamed.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, test } from "vitest";

import {
  BROWSER_NAMES,
  SelectorSchema,
  UI_OBSERVATION_KEYS,
  UI_STEP_ACTIONS,
  UiActionSchema,
  UiStepSchema,
} from "../src/contract.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const schemasDir = path.resolve(here, "../../../schemas");
const available = existsSync(path.join(schemasDir, "executable-plan.v1.json"));

interface JsonSchema {
  $defs: Record<string, { properties: Record<string, { enum?: string[]; default?: unknown }>; required?: string[]; additionalProperties?: boolean }>;
}

function load(name: string): JsonSchema {
  return JSON.parse(readFileSync(path.join(schemasDir, name), "utf8")) as JsonSchema;
}

describe.skipIf(!available)("FR-23 contract drift against /schemas", () => {
  test("Selector, UiStep and UiAction mirror the executable-plan schema", () => {
    const defs = load("executable-plan.v1.json").$defs;
    expect(Object.keys(SelectorSchema.shape).sort()).toEqual(Object.keys(defs.Selector!.properties).sort());
    expect(Object.keys(UiStepSchema.shape).sort()).toEqual(Object.keys(defs.UiStep!.properties).sort());
    expect(Object.keys(UiActionSchema.shape).sort()).toEqual(Object.keys(defs.UiAction!.properties).sort());
    expect([...UI_STEP_ACTIONS].sort()).toEqual([...(defs.UiStep!.properties.action!.enum ?? [])].sort());
    expect([...BROWSER_NAMES].sort()).toEqual([...(defs.UiAction!.properties.browser!.enum ?? [])].sort());
    expect(defs.UiStep!.properties.timeout_ms!.default).toBe(10_000);
    expect(defs.UiAction!.properties.viewport!.default).toEqual([1280, 800]);
    for (const name of ["Selector", "UiStep", "UiAction"]) {
      expect(defs[name]!.additionalProperties).toBe(false);
    }
  });

  test("UiObservation keys match the execution-receipt schema", () => {
    const obs = load("execution-receipt.v1.json").$defs.UiObservation!;
    expect([...UI_OBSERVATION_KEYS].sort()).toEqual(Object.keys(obs.properties).sort());
    expect(obs.additionalProperties).toBe(false);
    for (const key of obs.required ?? []) {
      expect(UI_OBSERVATION_KEYS).toContain(key);
    }
  });

  test("ui-result infra only uses InfraStatus field names", () => {
    const infra = load("execution-receipt.v1.json").$defs.InfraStatus!;
    for (const key of ["browser_available", "errors", "timed_out", "runner_ok", "blocked_egress_attempts"]) {
      expect(Object.keys(infra.properties)).toContain(key);
    }
  });
});
