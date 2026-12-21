// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import ts from "typescript";
import { describe, expect, it } from "vitest";

const SRC = fileURLToPath(new URL("..", import.meta.url));
/** Attributes that are read out to people and therefore must come from the catalogs. */
const HUMAN_ATTRIBUTES = new Set(["aria-label", "aria-description", "aria-valuetext", "title", "placeholder", "alt", "label", "legend", "caption"]);
/** Text that is not language: product name, units, separators, code samples, file names. */
const ALLOWED = [/^BugClone$/, /^[\s\-–—·•|/:()%×→#.,0-9]*$/, /^(px|ms|s|B|KiB|MiB|GiB)$/, /^bugclone\b/, /^(env|file|keyring):\S+$/];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "test" ? [] : sourceFiles(path);
    return name.endsWith(".tsx") && !name.endsWith(".test.tsx") ? [path] : [];
  });
}

function hasWords(text: string): boolean {
  const trimmed = text.replace(/\s+/g, " ").trim();
  if (!trimmed || !/[A-Za-zА-Яа-яЁё]{2,}/.test(trimmed)) return false;
  return !ALLOWED.some((re) => re.test(trimmed));
}

export function findHardCodedText(file: string, source: string): string[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found: string[] = [];
  const where = (node: ts.Node) => `${relative(SRC, file).replace(/\\/g, "/")}:${sf.getLineAndCharacterOfPosition(node.getStart()).line + 1}`;
  const visit = (node: ts.Node) => {
    if (ts.isJsxText(node) && hasWords(node.text)) found.push(`${where(node)} text "${node.text.trim()}"`);
    if (ts.isJsxAttribute(node) && node.initializer && ts.isStringLiteral(node.initializer)) {
      const name = node.name.getText(sf);
      if (HUMAN_ATTRIBUTES.has(name) && hasWords(node.initializer.text)) found.push(`${where(node)} ${name}="${node.initializer.text}"`);
    }
    if (ts.isJsxExpression(node) && node.expression && ts.isStringLiteral(node.expression) && node.parent && (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))) {
      if (hasWords(node.expression.text)) found.push(`${where(node)} literal "${node.expression.text}"`);
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return found;
}

describe("no hard-coded UI strings (FP-31, NFR-28)", () => {
  it("FP-31: the scanner flags text, labelled attributes and string children", () => {
    const sample = `export const A = () => <div title="Open menu"><span aria-label={x}>Save now</span>{"Cancel it"}{" · "}<b>{t("k")}</b>BugClone</div>;`;
    expect(findHardCodedText(join(SRC, "sample.tsx"), sample).map((f) => f.replace(/^.*?:\d+ /, ""))).toEqual([
      'title="Open menu"',
      'text "Save now"',
      'literal "Cancel it"',
    ]);
  });

  it("FP-31: components render human text only through the translation catalogs", () => {
    const findings = sourceFiles(SRC).flatMap((file) => findHardCodedText(file, readFileSync(file, "utf8")));
    expect(findings).toEqual([]);
  });
});
