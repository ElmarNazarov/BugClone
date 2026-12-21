#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Generate src/generated/api-types.ts from the JSON Schemas exported by bugclone_domain.
 *
 * Inputs: every /schemas/api/*.json plus the top-level schemas that API responses embed
 * (capsule manifest, oracle result, test plan). Each file is self-contained (pydantic `$defs`);
 * they are merged into one schema whose `definitions` hold every model exactly once, so each
 * type is emitted once. A definition that differs between files is a contract error and fails.
 *
 *   node scripts/generate-types.mjs           write the file
 *   node scripts/generate-types.mjs --check   exit 1 when the committed file is stale
 */
import { readFile, readdir, writeFile, mkdir } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { compile } from "json-schema-to-typescript";

const here = dirname(fileURLToPath(import.meta.url));
const packageRoot = resolve(here, "..");
const repoRoot = resolve(packageRoot, "..", "..");
const schemaRoot = join(repoRoot, "schemas");
const output = join(packageRoot, "src", "generated", "api-types.ts");
const EXTRA_SCHEMAS = ["capsule.v1.json", "oracle-result.v1.json", "test-plan.v1.json"];
const ROOT_META = new Set(["$schema", "$id", "$defs"]);

function rewriteRefs(node) {
  if (Array.isArray(node)) return node.map(rewriteRefs);
  if (node === null || typeof node !== "object") return node;
  if (typeof node.$ref === "string") {
    // `{"$ref": ..., "default": ...}` would make the generator emit a duplicate alias of the
    // referenced type (ExportGate2); siblings carry no type information, so keep the ref alone.
    if (!node.$ref.startsWith("#/$defs/")) throw new Error(`unsupported $ref ${node.$ref}`);
    return { $ref: `#/definitions/${node.$ref.slice("#/$defs/".length)}` };
  }
  const out = {};
  for (const [key, value] of Object.entries(node)) out[key] = rewriteRefs(value);
  return out;
}

/**
 * Pydantic titles every property ("Case Id"); json-schema-to-typescript would turn each into a
 * named alias (`CaseId14`). Keep titles only on definitions so properties are emitted inline.
 */
function stripNestedTitles(node, isDefinitionRoot = true) {
  if (Array.isArray(node)) return node.map((item) => stripNestedTitles(item, false));
  if (node === null || typeof node !== "object") return node;
  const out = {};
  for (const [key, value] of Object.entries(node)) {
    if (key === "title" && !isDefinitionRoot && typeof value === "string") continue;
    if (key === "properties" && value && typeof value === "object" && !Array.isArray(value)) {
      out.properties = Object.fromEntries(
        Object.entries(value).map(([name, sub]) => [name, stripNestedTitles(sub, false)]),
      );
    } else {
      out[key] = stripNestedTitles(value, false);
    }
  }
  return out;
}

function stable(value) {
  if (Array.isArray(value)) return value.map(stable);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.keys(value)
      .sort()
      .map((key) => [key, stable(value[key])]),
  );
}

export async function buildSchema() {
  const apiDir = join(schemaRoot, "api");
  const files = (await readdir(apiDir))
    .filter((name) => name.endsWith(".json"))
    .sort()
    .map((name) => join(apiDir, name));
  for (const extra of EXTRA_SCHEMAS) files.push(join(schemaRoot, extra));

  const definitions = new Map();
  const origins = new Map();
  const conflicts = [];
  const add = (name, schema, origin) => {
    const normalized = JSON.stringify(stable(schema));
    const existing = definitions.get(name);
    if (existing === undefined) {
      definitions.set(name, normalized);
      origins.set(name, origin);
    } else if (existing !== normalized) {
      conflicts.push(`${name} (${origins.get(name)} vs ${origin})`);
    }
  };

  for (const file of files) {
    const schema = JSON.parse(await readFile(file, "utf8"));
    const origin = file.slice(schemaRoot.length + 1).replaceAll("\\", "/");
    const title = schema.title;
    if (typeof title !== "string" || !/^[A-Za-z][A-Za-z0-9]*$/.test(title)) {
      throw new Error(`${origin}: missing or invalid title`);
    }
    for (const [name, def] of Object.entries(schema.$defs ?? {})) {
      add(name, stripNestedTitles(rewriteRefs(def)), origin);
    }
    const root = Object.fromEntries(Object.entries(schema).filter(([key]) => !ROOT_META.has(key)));
    add(title, stripNestedTitles(rewriteRefs(root)), origin);
  }
  if (conflicts.length > 0) {
    throw new Error(`conflicting definitions across schema files:\n  ${conflicts.join("\n  ")}`);
  }
  const sorted = [...definitions.keys()].sort();
  return {
    title: "BugCloneApiSchemas",
    type: "object",
    additionalProperties: false,
    definitions: Object.fromEntries(sorted.map((name) => [name, JSON.parse(definitions.get(name))])),
    count: sorted.length,
    files: files.length,
  };
}

export async function render() {
  const { count, files, ...schema } = await buildSchema();
  const banner = [
    "/* eslint-disable */",
    "/**",
    " * GENERATED by scripts/generate-types.mjs from /schemas/api/*.json and",
    ` * ${EXTRA_SCHEMAS.join(", ")} (${files} files, ${count} definitions).`,
    " * Do not edit: run `pnpm --filter @bugclone/sdk generate:types` after the schemas change.",
    " */",
  ].join("\n");
  const ts = await compile(schema, "BugCloneApiSchemas", {
    bannerComment: banner,
    unreachableDefinitions: true,
    additionalProperties: false,
    strictIndexSignatures: true,
    enableConstEnums: false,
    format: true,
    style: { singleQuote: false, semi: true, trailingComma: "all", printWidth: 120, endOfLine: "lf" },
    cwd: schemaRoot,
    declareExternallyReferenced: true,
  });
  // The synthetic root interface is empty; drop it so only real contracts are exported.
  return ts.replace(/export interface BugCloneApiSchemas \{\s*\}\n*/u, "").replace(/\r\n/g, "\n");
}

async function main() {
  const check = process.argv.includes("--check");
  const generated = await render();
  if (check) {
    let current = "";
    try {
      current = await readFile(output, "utf8");
    } catch {
      current = "";
    }
    if (current !== generated) {
      console.error("src/generated/api-types.ts is stale: run `pnpm --filter @bugclone/sdk generate:types`");
      process.exit(1);
    }
    console.log("api-types.ts is up to date");
    return;
  }
  await mkdir(dirname(output), { recursive: true });
  await writeFile(output, generated, "utf8");
  console.log(`wrote ${output.slice(packageRoot.length + 1).replaceAll("\\", "/")}`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exit(1);
  });
}
