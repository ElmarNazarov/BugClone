#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Build the extension for Chromium and Firefox into dist/<target>/ (or --out <dir>/<target>/).
 *   node scripts/build.mjs [--target chromium|firefox] [--out <dir>]
 * Bundles are self-contained IIFEs (no remote code, no eval); manifests differ per target.
 */
import { build } from "esbuild";
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { deflateSync } from "node:zlib";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const TARGETS = { chromium: ["chrome121"], firefox: ["firefox140"] };
const ENTRIES = {
  background: "src/background/index.ts",
  content: "src/content/index.ts",
  popup: "src/ui/popup.ts",
  options: "src/ui/options.ts",
  preview: "src/ui/preview.ts",
};
const STATIC = ["popup.html", "options.html", "preview.html", "common.css", "popup.css", "options.css", "preview.css"];

function parseArgs(argv) {
  const out = { targets: Object.keys(TARGETS), outDir: join(root, "dist") };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--target") {
      const t = argv[++i];
      if (!(t in TARGETS)) throw new Error(`unknown target: ${t}`);
      out.targets = [t];
    } else if (a === "--out") {
      out.outDir = resolve(argv[++i]);
    } else {
      throw new Error(`unknown argument: ${a}`);
    }
  }
  return out;
}

// ---------------------------------------------------------------- icons (generated, deterministic)
const CRC = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}
/** Red rounded badge with a white "record" dot. */
export function iconPng(size) {
  const raw = Buffer.alloc((size * 4 + 1) * size);
  const c = (size - 1) / 2;
  const outer = size * 0.48;
  const inner = size * 0.2;
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    for (let x = 0; x < size; x++) {
      const d = Math.hypot(x - c, y - c);
      const o = y * (size * 4 + 1) + 1 + x * 4;
      let rgba = [0, 0, 0, 0];
      if (d <= inner) rgba = [255, 255, 255, 255];
      else if (d <= outer) rgba = [183, 28, 28, 255];
      else if (d <= outer + 1) rgba = [183, 28, 28, Math.round(255 * (outer + 1 - d))];
      raw.set(rgba, o);
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

async function loadManifestBuilder() {
  const r = await build({
    entryPoints: [join(root, "src/shared/manifest.ts")],
    bundle: true,
    format: "esm",
    platform: "neutral",
    write: false,
    logLevel: "silent",
  });
  const code = r.outputFiles[0].text;
  return import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
}

export async function buildExtension({ targets, outDir }) {
  const { buildManifest } = await loadManifestBuilder();
  const results = [];
  for (const target of targets) {
    const dir = join(outDir, target);
    rmSync(dir, { recursive: true, force: true });
    mkdirSync(join(dir, "icons"), { recursive: true });
    await build({
      entryPoints: Object.fromEntries(Object.entries(ENTRIES).map(([k, v]) => [k, join(root, v)])),
      outdir: dir,
      bundle: true,
      format: "iife",
      target: TARGETS[target],
      platform: "browser",
      charset: "utf8",
      legalComments: "none",
      // syntax-only minification: drops dead target-specific branches, keeps code readable for review
      minifySyntax: true,
      sourcemap: false,
      define: { __TARGET__: JSON.stringify(target), __VERSION__: JSON.stringify(pkg.version) },
      logLevel: "warning",
    });
    for (const f of STATIC) copyFileSync(join(root, "src/ui", f), join(dir, f));
    for (const size of [16, 32, 48, 128]) writeFileSync(join(dir, "icons", `icon-${size}.png`), iconPng(size));
    const manifest = buildManifest(target, pkg.version);
    writeFileSync(join(dir, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);
    results.push({ target, dir });
  }
  return results;
}

const invokedDirectly = process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (invokedDirectly) {
  try {
    const opts = parseArgs(process.argv.slice(2));
    for (const r of await buildExtension(opts)) console.log(`built ${r.target} -> ${r.dir}`);
  } catch (e) {
    console.error(`build failed: ${e instanceof Error ? e.message : String(e)}`);
    process.exit(1);
  }
}
