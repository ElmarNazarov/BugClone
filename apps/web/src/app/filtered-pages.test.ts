// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { artifactFiltersFrom, inboxFiltersFrom, runFiltersFrom } from "@/lib/list-filters";

const SRC = join(process.cwd(), "src");
const PROJECT = join(SRC, "app", "(app)", "projects", "[projectId]");

/** "use client" as the first statement (after comments) makes every export a client reference on the server. */
function isClientModule(source: string): boolean {
  let rest = source;
  for (;;) {
    rest = rest.trimStart();
    if (rest.startsWith("//")) {
      const end = rest.indexOf("\n");
      rest = end === -1 ? "" : rest.slice(end + 1);
    } else if (rest.startsWith("/*")) {
      const end = rest.indexOf("*/", 2);
      rest = end === -1 ? "" : rest.slice(end + 2);
    } else {
      break;
    }
  }
  return rest.startsWith('"use client"') || rest.startsWith("'use client'");
}

function moduleOf(specifier: string): string {
  const base = join(SRC, specifier.replace(/^@\//, ""));
  const found = [`${base}.ts`, `${base}.tsx`].find((candidate) => existsSync(candidate));
  if (!found) throw new Error(`cannot resolve ${specifier}`);
  return found;
}

/** The module a server page imports the named binding from. */
function importSource(page: string, binding: string): string {
  const source = readFileSync(page, "utf8");
  const match = new RegExp(`import\\s*\\{[^}]*\\b${binding}\\b[^}]*\\}\\s*from\\s*"([^"]+)"`).exec(source);
  if (!match) throw new Error(`${binding} is not imported by ${page}`);
  return match[1]!;
}

describe("filtered project list pages render on the server", () => {
  // Regression for ef4cbe7: the approvals, artifacts and runs pages called their URL filter parsers
  // from "use client" modules; on the server those are client references, so ?status=… pages failed.
  it.each([
    ["approvals", "inboxFiltersFrom"],
    ["artifacts", "artifactFiltersFrom"],
    ["runs", "runFiltersFrom"],
  ])("[FP-31] the %s page calls %s from a server-safe module", (route, binding) => {
    const page = join(PROJECT, route, "page.tsx");
    expect(isClientModule(readFileSync(page, "utf8"))).toBe(false);
    const target = moduleOf(importSource(page, binding));
    expect(isClientModule(readFileSync(target, "utf8")), `${binding} comes from a client module`).toBe(false);
  });

  it("[FP-31] the parsers turn raw search params into filters and ignore unknown values", () => {
    expect(inboxFiltersFrom({})).toEqual({ status: "PENDING", type: "" });
    expect(inboxFiltersFrom({ status: "all", type: "nope" })).toEqual({ status: "all", type: "" });
    expect(runFiltersFrom({ status: "bogus", kind: ["also-bogus"] })).toEqual({ status: "", kind: "" });
    expect(artifactFiltersFrom({ role: "bogus" })).toEqual({ role: "", status: "", classification: "" });
  });
});
