#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Generates src/lib/api/types.gen.ts from the contract-first REST DTO schemas in /schemas/api.
//
// Every schema file carries its own copy of the shared `$defs`. They are merged into one
// definition table (identical names must have identical content, otherwise generation fails
// loudly so that contract drift is never silently papered over) and compiled once, so each
// type is declared exactly once.
//
// Usage: node scripts/gen-types.mjs          (write)
//        node scripts/gen-types.mjs --check  (exit 1 when the committed file is stale)
import { readFileSync, readdirSync, writeFileSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

import { compile } from "json-schema-to-typescript";

const here = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(here, "..");
const schemaDir = resolve(webRoot, "../../schemas/api");
const contractDir = resolve(webRoot, "../../schemas");
const outFile = join(webRoot, "src/lib/api/types.gen.ts");
// Non-API contract documents that REST responses embed as free-form JSON (e.g. CapsuleOut.manifest).
const EXTRA_CONTRACTS = ["capsule.v1.json"];
const ROOT_NAME = "ApiDtos";

/** Recursively normalise a schema node for json-schema-to-typescript. */
function normalize(node, isDefRoot = false) {
  if (Array.isArray(node)) return node.map((n) => normalize(n));
  if (node === null || typeof node !== "object") return node;
  // `{"$ref": ..., "default": ...}` would be re-declared as a fresh alias (RunProfile1, ...);
  // a plain reference keeps one name per definition.
  if (typeof node.$ref === "string") return { $ref: node.$ref };
  const out = {};
  for (const [key, value] of Object.entries(node)) {
    // Property-level titles would otherwise become hundreds of colliding type aliases.
    if (key === "title" && !isDefRoot) continue;
    if (key === "$schema" || key === "$id" || key === "discriminator") continue;
    if (key === "properties" || key === "$defs" || key === "patternProperties") {
      out[key] = Object.fromEntries(
        Object.entries(value).map(([k, v]) => [k, normalize(v, key === "$defs")]),
      );
      continue;
    }
    out[key] = normalize(value);
  }
  // JSON Schema 2020-12 tuples (pydantic `tuple[...]`) -> draft-07 tuple form understood by the compiler.
  if (Array.isArray(out.prefixItems)) {
    out.items = out.prefixItems;
    out.additionalItems = false;
    out.minItems = out.prefixItems.length;
    out.maxItems = out.prefixItems.length;
    delete out.prefixItems;
  }
  return out;
}

function stripMeta(schema) {
  const rest = { ...schema };
  delete rest.$defs;
  delete rest.$id;
  delete rest.$schema;
  return rest;
}

export async function generate() {
  const files = readdirSync(schemaDir)
    .filter((f) => f.endsWith(".json"))
    .sort();
  if (files.length === 0) throw new Error(`no schemas found in ${schemaDir}`);
  const defs = {};
  const roots = [];
  const put = (name, schema, origin) => {
    if (name in defs && !isDeepStrictEqual(defs[name].schema, schema)) {
      throw new Error(
        `conflicting definitions for "${name}" in ${defs[name].origin} and ${origin}; fix the schema export`,
      );
    }
    defs[name] = { schema, origin };
  };
  const sources = [
    ...files.map((file) => ({ file, path: join(schemaDir, file), name: file.replace(/\.json$/, "") })),
    ...EXTRA_CONTRACTS.map((file) => {
      const path = join(contractDir, file);
      return { file, path, name: JSON.parse(readFileSync(path, "utf8")).title };
    }),
  ];
  for (const { file, path, name } of sources) {
    const raw = JSON.parse(readFileSync(path, "utf8"));
    for (const [defName, defSchema] of Object.entries(raw.$defs ?? {})) {
      put(defName, defSchema, file);
    }
    put(name, stripMeta(raw), file);
    roots.push(name);
  }
  const combined = normalize({
    title: ROOT_NAME,
    description: "Index of every REST DTO exported from bugclone_domain.models.api.",
    type: "object",
    additionalProperties: false,
    required: roots,
    properties: Object.fromEntries(roots.map((r) => [r, { $ref: `#/$defs/${r}` }])),
    $defs: Object.fromEntries(Object.entries(defs).map(([k, v]) => [k, v.schema])),
  });
  combined.title = ROOT_NAME;
  const banner = [
    "/* eslint-disable */",
    "// GENERATED FILE - do not edit by hand.",
    "// Source: schemas/api/*.json (bugclone_domain.models.api) and schemas/capsule.v1.json.",
    "// Regenerate with: pnpm --filter @bugclone/web gen:types",
  ].join("\n");
  const ts = await compile(combined, ROOT_NAME, {
    bannerComment: banner,
    additionalProperties: false,
    unreachableDefinitions: true,
    strictIndexSignatures: true,
    ignoreMinAndMaxItems: false,
    maxItems: 4,
    unknownAny: true,
    format: true,
    style: { singleQuote: false, trailingComma: "all", printWidth: 100 },
  });
  return ts.replace(/\r\n/g, "\n");
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const check = process.argv.includes("--check");
  const ts = await generate();
  if (check) {
    const current = existsSync(outFile) ? readFileSync(outFile, "utf8") : "";
    if (current !== ts) {
      console.error("types.gen.ts is stale: run `pnpm --filter @bugclone/web gen:types`");
      process.exit(1);
    }
    console.log("types.gen.ts is up to date");
  } else {
    writeFileSync(outFile, ts, { encoding: "utf8" });
    console.log(`wrote ${outFile}`);
  }
}
