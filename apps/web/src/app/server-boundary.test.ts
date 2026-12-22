// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

import ts from "typescript";
import { describe, expect, it } from "vitest";

const SRC = join(process.cwd(), "src");

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

/** True when the module's directive prologue holds "use client" (parsed, not matched with a regex). */
export function isClientModule(source: string): boolean {
  const sf = ts.createSourceFile("module.tsx", source, ts.ScriptTarget.Latest, false, ts.ScriptKind.TSX);
  for (const statement of sf.statements) {
    if (!ts.isExpressionStatement(statement) || !ts.isStringLiteral(statement.expression)) return false;
    if (statement.expression.text === "use client") return true;
  }
  return false;
}

function resolveAlias(specifier: string): string | null {
  if (!specifier.startsWith("@/")) return null;
  const base = join(SRC, specifier.slice(2));
  for (const candidate of [`${base}.tsx`, `${base}.ts`, join(base, "index.tsx"), join(base, "index.ts")]) {
    if (existsSync(candidate)) return candidate;
  }
  return null;
}

/**
 * Server components may render client components, but a plain function exported by a "use client"
 * module is only a client reference on the server: calling it there fails at request time.
 */
export function serverCallsIntoClient(file: string, source: string): string[] {
  if (isClientModule(source)) return [];
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const problems: string[] = [];
  for (const statement of sf.statements) {
    if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier)) continue;
    if (statement.importClause?.isTypeOnly) continue;
    const target = resolveAlias(statement.moduleSpecifier.text);
    if (!target || !isClientModule(readFileSync(target, "utf8"))) continue;
    const bindings = statement.importClause?.namedBindings;
    if (!bindings || !ts.isNamedImports(bindings)) continue;
    for (const element of bindings.elements) {
      if (element.isTypeOnly) continue;
      const name = element.name.text;
      if (!/^[A-Z]/.test(name)) problems.push(`${relative(SRC, file).replace(/\\/g, "/")}: ${name} from ${statement.moduleSpecifier.text}`);
    }
  }
  return problems;
}

describe("server/client module boundary (FP-31 robustness)", () => {
  it("FP-31: the checker flags a function imported from a client module into a server module", () => {
    const sample = `import { ArtifactsView, artifactFiltersFrom } from "@/features/artifacts/artifacts-view";\nexport default function P() { return null; }`;
    expect(serverCallsIntoClient(join(SRC, "app", "sample.tsx"), sample)).toEqual(["app/sample.tsx: artifactFiltersFrom from @/features/artifacts/artifacts-view"]);
  });

  it("[FP-31] a client module is one whose directive prologue holds \"use client\", detected in linear time", () => {
    expect(isClientModule('"use client";\nexport const x = 1;')).toBe(true);
    expect(isClientModule("// SPDX-License-Identifier: Apache-2.0\n/* note */\n\n'use client';\n")).toBe(true);
    expect(isClientModule('"use strict";\n"use client";\n')).toBe(true);
    expect(isClientModule('import x from "y";\n"use client";\n')).toBe(false);
    expect(isClientModule('const s = "use client";\n')).toBe(false);
    const started = performance.now();
    expect(isClientModule(`/*${"*/\n/*".repeat(20_000)}`)).toBe(false);
    expect(performance.now() - started).toBeLessThan(1000);
  });

  it("FP-31: server components import only components (and types) from client modules", () => {
    const appFiles = files(join(SRC, "app"));
    expect(appFiles.flatMap((file) => serverCallsIntoClient(file, readFileSync(file, "utf8")))).toEqual([]);
  });
});
