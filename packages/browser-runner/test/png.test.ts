// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { deflateSync } from "node:zlib";

import { afterEach, beforeEach, describe, expect, test } from "vitest";

import { DIFF_SCHEMA_VERSION, EXIT_DIFFERENT, EXIT_INFRA, EXIT_OK, EXIT_USAGE, main } from "../src/cli.js";
import { PngError, crc32, decodePng, diffImages, diffPngs, encodePng, type RgbaImage } from "../src/png.js";

let dir: string;
beforeEach(() => {
  dir = mkdtempSync(path.join(os.tmpdir(), "bctest-png-"));
});
afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

function solid(width: number, height: number, rgba: [number, number, number, number]): RgbaImage {
  const data = new Uint8Array(width * height * 4);
  for (let i = 0; i < width * height; i++) data.set(rgba, i * 4);
  return { width, height, data };
}

function chunk(type: string, data: Uint8Array): Buffer {
  const typeBytes = Buffer.from(type, "latin1");
  const head = Buffer.alloc(4);
  head.writeUInt32BE(data.length);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(typeBytes, data));
  return Buffer.concat([head, typeBytes, data, crc]);
}

/** Hand-built PNG with explicit scanlines (filter byte + raw bytes per row). */
function rawPng(width: number, height: number, depth: number, colorType: number, rows: number[][], extra: Buffer[] = [], interlace = 0): Buffer {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr.set([depth, colorType, 0, 0, interlace], 8);
  const raw = Buffer.from(rows.flat());
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", ihdr),
    ...extra,
    chunk("IDAT", deflateSync(raw)),
    chunk("IEND", new Uint8Array()),
  ]);
}

describe("FP-07 PNG codec for screenshot diffs", () => {
  test("[FP-07] encode/decode round-trips RGBA pixels exactly and deterministically", () => {
    const image = solid(3, 2, [10, 20, 30, 255]);
    image.data.set([200, 100, 50, 128], 4);
    const bytes = encodePng(image);
    expect(Buffer.from(bytes).subarray(1, 4).toString("latin1")).toBe("PNG");
    const back = decodePng(bytes);
    expect(back.width).toBe(3);
    expect(back.height).toBe(2);
    expect(Array.from(back.data)).toEqual(Array.from(image.data));
    expect(createHash("sha256").update(encodePng(image)).digest("hex")).toBe(createHash("sha256").update(bytes).digest("hex"));
  });

  test("[FP-07] all row filters are undone (sub, up, average, paeth) for RGB", () => {
    // 2x2 RGB; row 0 uses Sub, row 1 uses Paeth; then the same with Up/Average.
    const sub = rawPng(2, 2, 8, 2, [
      [1, 10, 20, 30, 5, 5, 5],
      [4, 1, 1, 1, 0, 0, 0],
    ]);
    expect(Array.from(decodePng(sub).data)).toEqual([10, 20, 30, 255, 15, 25, 35, 255, 11, 21, 31, 255, 15, 25, 35, 255]);
    const upAvg = rawPng(2, 2, 8, 2, [
      [0, 100, 100, 100, 50, 50, 50],
      [2, 1, 2, 3, 0, 0, 0],
    ]);
    expect(Array.from(decodePng(upAvg).data.subarray(8))).toEqual([101, 102, 103, 255, 50, 50, 50, 255]);
    const avg = rawPng(2, 1, 8, 2, [[3, 20, 40, 60, 10, 10, 10]]);
    expect(Array.from(decodePng(avg).data)).toEqual([20, 40, 60, 255, 20, 30, 40, 255]);
  });

  test("[FP-07] greyscale, grey+alpha, 16-bit, palette with tRNS and 1-bit images decode to RGBA", () => {
    expect(Array.from(decodePng(rawPng(1, 1, 8, 0, [[0, 77]])).data)).toEqual([77, 77, 77, 255]);
    expect(Array.from(decodePng(rawPng(1, 1, 8, 4, [[0, 77, 9]])).data)).toEqual([77, 77, 77, 9]);
    expect(Array.from(decodePng(rawPng(1, 1, 16, 6, [[0, 1, 2, 3, 4, 5, 6, 7, 8]])).data)).toEqual([1, 3, 5, 7]);
    const palette = chunk("PLTE", Uint8Array.from([255, 0, 0, 0, 0, 255]));
    const trns = chunk("tRNS", Uint8Array.from([128]));
    expect(Array.from(decodePng(rawPng(2, 1, 8, 3, [[0, 0, 1]], [palette, trns])).data)).toEqual([255, 0, 0, 128, 0, 0, 255, 255]);
    // 1-bit greyscale: 0b10100000 -> white, black, white
    expect(Array.from(decodePng(rawPng(3, 1, 1, 0, [[0, 0b10100000]])).data)).toEqual([
      255, 255, 255, 255, 0, 0, 0, 255, 255, 255, 255, 255,
    ]);
  });

  test("[FP-07] corrupt, interlaced and non-PNG inputs are refused instead of guessed", () => {
    const good = Buffer.from(encodePng(solid(2, 2, [1, 2, 3, 255])));
    const corrupt = Buffer.from(good);
    corrupt[20] = corrupt[20]! ^ 0xff; // inside IHDR -> CRC mismatch
    expect(() => decodePng(corrupt)).toThrow(/bad CRC/);
    expect(() => decodePng(Buffer.from("element-png"))).toThrow(PngError);
    expect(() => decodePng(rawPng(1, 1, 8, 2, [[0, 1, 2, 3]], [], 1))).toThrow(/interlaced/);
    expect(() => decodePng(rawPng(1, 1, 4, 2, [[0, 1]]))).toThrow(/unsupported colour type 2 at bit depth 4/);
    expect(() => decodePng(good.subarray(0, good.length - 12))).toThrow(/IEND/);
  });
});

describe("FP-07 screenshot pixel diffs", () => {
  test("[FP-07] identical images have no differing pixels", () => {
    const { diff, mask } = diffImages(solid(4, 3, [9, 9, 9, 255]), solid(4, 3, [9, 9, 9, 255]));
    expect(diff).toMatchObject({ comparable: true, differing_pixels: 0, ratio: 0, bbox: null, max_delta: 0, total_pixels: 12 });
    expect(mask?.width).toBe(4);
  });

  test("[FP-07] differing pixels are counted above the threshold with their bounding box", () => {
    const a = solid(10, 10, [255, 255, 255, 255]);
    const b = solid(10, 10, [255, 255, 255, 255]);
    b.data.set([250, 255, 255, 255], (2 * 10 + 3) * 4); // below threshold 8
    b.data.set([0, 0, 0, 255], (4 * 10 + 6) * 4);
    b.data.set([0, 0, 0, 255], (7 * 10 + 2) * 4);
    const { diff, mask } = diffImages(a, b, 8);
    expect(diff).toMatchObject({ comparable: true, differing_pixels: 2, total_pixels: 100, ratio: 0.02, max_delta: 255 });
    expect(diff.bbox).toEqual([2, 4, 5, 4]);
    expect(Array.from(mask!.data.subarray((4 * 10 + 6) * 4, (4 * 10 + 6) * 4 + 4))).toEqual([255, 0, 0, 255]);
    expect(diffImages(a, b, 0).diff.differing_pixels).toBe(3);
    expect(() => diffImages(a, b, 300)).toThrow(RangeError);
  });

  test("[FP-07] different sizes and undecodable screenshots are not comparable", () => {
    expect(diffImages(solid(2, 2, [0, 0, 0, 255]), solid(2, 3, [0, 0, 0, 255])).diff).toMatchObject({
      comparable: false,
      reason: "size differs: 2x2 vs 2x3",
      ratio: 1,
    });
    const out = diffPngs(Buffer.from("page-png:x"), encodePng(solid(1, 1, [0, 0, 0, 255])));
    expect(out.diff.comparable).toBe(false);
    expect(out.diff.reason).toMatch(/^undecodable screenshot: not a PNG file/);
    expect(out.mask).toBeNull();
  });
});

describe("FP-07 CLI --diff", () => {
  const io = (): { out: string[]; err: string[]; deps: { stdout: (s: string) => void; stderr: (s: string) => void } } => {
    const out: string[] = [];
    const err: string[] = [];
    return { out, err, deps: { stdout: (s) => void out.push(s), stderr: (s) => void err.push(s) } };
  };

  test("[FP-07] equal screenshots exit 0 with a report, different ones exit 1 and write a mask", async () => {
    const a = path.join(dir, "a.png");
    const b = path.join(dir, "b.png");
    const base = solid(4, 4, [30, 30, 30, 255]);
    writeFileSync(a, encodePng(base));
    writeFileSync(b, encodePng(base));
    let cap = io();
    expect(await main(["--diff", a, "--against", b], cap.deps)).toBe(EXIT_OK);
    const same = JSON.parse(cap.out.join("")) as Record<string, unknown>;
    expect(same).toMatchObject({ schema_version: DIFF_SCHEMA_VERSION, comparable: true, differing_pixels: 0, within_tolerance: true });
    expect(String(same.baseline && (same.baseline as { sha256: string }).sha256)).toMatch(/^sha256:[0-9a-f]{64}$/);

    const changed = solid(4, 4, [30, 30, 30, 255]);
    changed.data.set([200, 30, 30, 255], 0);
    writeFileSync(b, encodePng(changed));
    const maskFile = path.join(dir, "mask.png");
    cap = io();
    expect(await main(["--diff", a, "--against", b, "--diff-out", maskFile], cap.deps)).toBe(EXIT_DIFFERENT);
    const report = JSON.parse(cap.out.join("")) as Record<string, unknown>;
    expect(report).toMatchObject({ differing_pixels: 1, ratio: 0.0625, within_tolerance: false, mask: maskFile, bbox: [0, 0, 1, 1] });
    expect(decodePng(readFileSync(maskFile)).width).toBe(4);

    cap = io();
    expect(await main(["--diff", a, "--against", b, "--max-ratio", "0.1"], cap.deps)).toBe(EXIT_OK);
    cap = io();
    expect(await main(["--diff", a, "--against", b, "--threshold", "200"], cap.deps)).toBe(EXIT_OK);
  });

  test("[FP-07] unreadable inputs exit 2 and bad options are usage errors", async () => {
    const a = path.join(dir, "a.png");
    writeFileSync(a, encodePng(solid(1, 1, [0, 0, 0, 255])));
    const notPng = path.join(dir, "x.png");
    writeFileSync(notPng, "not a png");
    let cap = io();
    expect(await main(["--diff", a, "--against", notPng], cap.deps)).toBe(EXIT_INFRA);
    expect(JSON.parse(cap.out.join(""))).toMatchObject({ comparable: false, within_tolerance: false });
    cap = io();
    expect(await main(["--diff", a, "--against", path.join(dir, "missing.png")], cap.deps)).toBe(EXIT_INFRA);
    expect(cap.err.join("")).toContain("cannot read --against image");
    cap = io();
    expect(await main(["--diff", a, "--against", dir], cap.deps)).toBe(EXIT_INFRA);
    expect(cap.err.join("")).toContain("cannot read --against image");
    expect(await main(["--diff", a], io().deps)).toBe(EXIT_USAGE);
    expect(await main(["--diff", a, "--against", a, "--threshold", "999"], io().deps)).toBe(EXIT_USAGE);
    expect(await main(["--threshold", "3", "--probe"], io().deps)).toBe(EXIT_USAGE);
  });
});
