// SPDX-License-Identifier: Apache-2.0
/**
 * PNG decoding, encoding and pixel diffs for screenshot comparison (FP-07), stdlib only (node:zlib).
 *
 * Screenshots are compared as straight 8-bit RGBA. Decoding supports every non-interlaced PNG a
 * browser or an image tool commonly writes: greyscale, RGB, palette, grey+alpha and RGBA, at bit
 * depths 1-16 where the PNG spec allows them (16-bit samples keep their high byte). Interlaced
 * (Adam7) images and images over {@link MAX_PIXELS} are refused with a {@link PngError} instead of
 * being guessed at. Every chunk CRC is verified.
 *
 * A diff never decides a verdict. It is evidence: how many pixels differ by more than the
 * per-channel `threshold`, where they are, and whether the two images were comparable at all.
 */
import { deflateSync, inflateSync } from "node:zlib";

export interface RgbaImage {
  width: number;
  height: number;
  /** width * height * 4 bytes, row-major, straight (non-premultiplied) alpha. */
  data: Uint8Array;
}

export class PngError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PngError";
  }
}

/** 40 megapixels: a full-page 1280 x 31250 capture; larger inputs are refused, not truncated. */
export const MAX_PIXELS = 40_000_000;
const SIGNATURE = Uint8Array.from([137, 80, 78, 71, 13, 10, 26, 10]);
const CHANNELS: Record<number, number> = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };
const ALLOWED_DEPTHS: Record<number, readonly number[]> = {
  0: [1, 2, 4, 8, 16],
  2: [8, 16],
  3: [1, 2, 4, 8],
  4: [8, 16],
  6: [8, 16],
};

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

export function crc32(...parts: Uint8Array[]): number {
  let crc = 0xffffffff;
  for (const part of parts) {
    for (let i = 0; i < part.length; i++) crc = (CRC_TABLE[(crc ^ part[i]!) & 0xff]! ^ (crc >>> 8)) >>> 0;
  }
  return (crc ^ 0xffffffff) >>> 0;
}

interface Header {
  width: number;
  height: number;
  depth: number;
  colorType: number;
}

function readHeader(view: DataView, data: Uint8Array): Header {
  if (data.length !== 13) throw new PngError("IHDR has the wrong length");
  const width = view.getUint32(0);
  const height = view.getUint32(4);
  const [depth, colorType, compression, filter, interlace] = [data[8]!, data[9]!, data[10]!, data[11]!, data[12]!];
  if (width === 0 || height === 0) throw new PngError("image has no pixels");
  if (width * height > MAX_PIXELS) throw new PngError(`image exceeds ${MAX_PIXELS} pixels`);
  if (!(colorType in CHANNELS) || !ALLOWED_DEPTHS[colorType]!.includes(depth)) {
    throw new PngError(`unsupported colour type ${colorType} at bit depth ${depth}`);
  }
  if (compression !== 0 || filter !== 0) throw new PngError("unknown compression or filter method");
  if (interlace !== 0) throw new PngError("interlaced (Adam7) PNGs are not supported");
  return { width, height, depth, colorType };
}

function paeth(a: number, b: number, c: number): number {
  const p = a + b - c;
  const pa = Math.abs(p - a);
  const pb = Math.abs(p - b);
  const pc = Math.abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  return pb <= pc ? b : c;
}

/** Undo the per-row filters in place; returns the raw scanlines without filter bytes. */
function unfilter(inflated: Uint8Array, header: Header): Uint8Array {
  const channels = CHANNELS[header.colorType]!;
  const bitsPerPixel = channels * header.depth;
  const stride = Math.ceil((header.width * bitsPerPixel) / 8);
  const bpp = Math.max(1, bitsPerPixel >> 3);
  if (inflated.length !== header.height * (stride + 1)) {
    throw new PngError("image data length does not match the header");
  }
  const out = new Uint8Array(header.height * stride);
  for (let y = 0; y < header.height; y++) {
    const type = inflated[y * (stride + 1)]!;
    const src = y * (stride + 1) + 1;
    const row = y * stride;
    const prev = row - stride;
    for (let x = 0; x < stride; x++) {
      const raw = inflated[src + x]!;
      const left = x >= bpp ? out[row + x - bpp]! : 0;
      const up = y > 0 ? out[prev + x]! : 0;
      const upLeft = y > 0 && x >= bpp ? out[prev + x - bpp]! : 0;
      let value: number;
      switch (type) {
        case 0:
          value = raw;
          break;
        case 1:
          value = raw + left;
          break;
        case 2:
          value = raw + up;
          break;
        case 3:
          value = raw + ((left + up) >> 1);
          break;
        case 4:
          value = raw + paeth(left, up, upLeft);
          break;
        default:
          throw new PngError(`unknown row filter ${type}`);
      }
      out[row + x] = value & 0xff;
    }
  }
  return out;
}

function sample(row: Uint8Array, offset: number, index: number, depth: number): number {
  if (depth === 8) return row[offset + index]!;
  if (depth === 16) return row[offset + index * 2]!;
  const perByte = 8 / depth;
  const byte = row[offset + Math.floor(index / perByte)]!;
  const shift = 8 - depth * ((index % perByte) + 1);
  return (byte >> shift) & ((1 << depth) - 1);
}

function scaleToByte(value: number, depth: number): number {
  return depth >= 8 ? value : Math.round((value * 255) / ((1 << depth) - 1));
}

export function decodePng(input: Uint8Array): RgbaImage {
  if (input.length < SIGNATURE.length + 12 || !SIGNATURE.every((b, i) => input[i] === b)) {
    throw new PngError("not a PNG file");
  }
  let header: Header | null = null;
  let palette: Uint8Array | null = null;
  let transparency: Uint8Array | null = null;
  const idat: Uint8Array[] = [];
  let offset = SIGNATURE.length;
  let ended = false;
  while (offset + 12 <= input.length) {
    const view = new DataView(input.buffer, input.byteOffset + offset, 8);
    const length = view.getUint32(0);
    const type = String.fromCharCode(...input.subarray(offset + 4, offset + 8));
    const dataStart = offset + 8;
    const dataEnd = dataStart + length;
    if (dataEnd + 4 > input.length) throw new PngError(`chunk ${type} is truncated`);
    const typeBytes = input.subarray(offset + 4, offset + 8);
    const data = input.subarray(dataStart, dataEnd);
    const stored = new DataView(input.buffer, input.byteOffset + dataEnd, 4).getUint32(0);
    if (crc32(typeBytes, data) !== stored) throw new PngError(`chunk ${type} has a bad CRC`);
    if (type === "IHDR") {
      header = readHeader(new DataView(data.buffer, data.byteOffset, data.length), data);
    } else if (type === "PLTE") {
      palette = data;
    } else if (type === "tRNS") {
      transparency = data;
    } else if (type === "IDAT") {
      idat.push(data);
    } else if (type === "IEND") {
      ended = true;
      break;
    }
    offset = dataEnd + 4;
  }
  if (!header) throw new PngError("missing IHDR chunk");
  if (!ended) throw new PngError("missing IEND chunk");
  if (idat.length === 0) throw new PngError("missing IDAT chunk");
  if (header.colorType === 3 && !palette) throw new PngError("palette image without PLTE chunk");
  let inflated: Uint8Array;
  try {
    inflated = inflateSync(Buffer.concat(idat));
  } catch {
    throw new PngError("image data does not inflate");
  }
  const raw = unfilter(inflated, header);
  const { width, height, depth, colorType } = header;
  const channels = CHANNELS[colorType]!;
  const stride = Math.ceil((width * channels * depth) / 8);
  const out = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    const row = y * stride;
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4;
      if (colorType === 3) {
        const index = sample(raw, row, x, depth);
        if (palette!.length < (index + 1) * 3) throw new PngError("palette index out of range");
        out[o] = palette![index * 3]!;
        out[o + 1] = palette![index * 3 + 1]!;
        out[o + 2] = palette![index * 3 + 2]!;
        out[o + 3] = transparency && index < transparency.length ? transparency[index]! : 255;
        continue;
      }
      const values: number[] = [];
      for (let c = 0; c < channels; c++) values.push(scaleToByte(sample(raw, row, x * channels + c, depth), depth));
      if (colorType === 0 || colorType === 4) {
        out[o] = out[o + 1] = out[o + 2] = values[0]!;
        out[o + 3] = colorType === 4 ? values[1]! : 255;
      } else {
        out[o] = values[0]!;
        out[o + 1] = values[1]!;
        out[o + 2] = values[2]!;
        out[o + 3] = colorType === 6 ? values[3]! : 255;
      }
    }
  }
  return { width, height, data: out };
}

function chunk(type: string, data: Uint8Array): Uint8Array {
  const typeBytes = Uint8Array.from(type, (c) => c.charCodeAt(0));
  const out = new Uint8Array(12 + data.length);
  const view = new DataView(out.buffer);
  view.setUint32(0, data.length);
  out.set(typeBytes, 4);
  out.set(data, 8);
  view.setUint32(8 + data.length, crc32(typeBytes, data));
  return out;
}

/** Encode 8-bit RGBA without filters (deterministic bytes for identical pixels). */
export function encodePng(image: RgbaImage): Uint8Array {
  const { width, height, data } = image;
  if (data.length !== width * height * 4) throw new PngError("pixel buffer does not match the size");
  const header = new Uint8Array(13);
  const view = new DataView(header.buffer);
  view.setUint32(0, width);
  view.setUint32(4, height);
  header.set([8, 6, 0, 0, 0], 8);
  const stride = width * 4;
  const raw = new Uint8Array(height * (stride + 1));
  for (let y = 0; y < height; y++) raw.set(data.subarray(y * stride, (y + 1) * stride), y * (stride + 1) + 1);
  const parts = [SIGNATURE, chunk("IHDR", header), chunk("IDAT", deflateSync(raw, { level: 9 })), chunk("IEND", new Uint8Array())];
  return Buffer.concat(parts);
}

export interface ImageDiff {
  comparable: boolean;
  reason: string | null;
  width: number | null;
  height: number | null;
  total_pixels: number;
  differing_pixels: number;
  /** differing / total, rounded to 6 decimals; 1 when the images are not comparable. */
  ratio: number;
  /** Largest per-channel difference seen (0-255). */
  max_delta: number;
  /** A pixel differs when any channel differs by more than this (0-255). */
  threshold: number;
  /** Bounding box of the differing pixels as [x, y, width, height]. */
  bbox: [number, number, number, number] | null;
}

export interface DiffOutput {
  diff: ImageDiff;
  /** Differing pixels in red over a faded copy of `a`; `null` when the sizes differ. */
  mask: RgbaImage | null;
}

export function diffImages(a: RgbaImage, b: RgbaImage, threshold = 0): DiffOutput {
  if (!Number.isInteger(threshold) || threshold < 0 || threshold > 255) {
    throw new RangeError("threshold must be an integer between 0 and 255");
  }
  if (a.width !== b.width || a.height !== b.height) {
    return {
      diff: {
        comparable: false,
        reason: `size differs: ${a.width}x${a.height} vs ${b.width}x${b.height}`,
        width: null,
        height: null,
        total_pixels: Math.max(a.width * a.height, b.width * b.height),
        differing_pixels: 0,
        ratio: 1,
        max_delta: 0,
        threshold,
        bbox: null,
      },
      mask: null,
    };
  }
  const { width, height } = a;
  const mask = new Uint8Array(width * height * 4);
  let differing = 0;
  let maxDelta = 0;
  let minX = width;
  let minY = height;
  let maxX = -1;
  let maxY = -1;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const o = (y * width + x) * 4;
      let delta = 0;
      for (let c = 0; c < 4; c++) delta = Math.max(delta, Math.abs(a.data[o + c]! - b.data[o + c]!));
      maxDelta = Math.max(maxDelta, delta);
      if (delta > threshold) {
        differing++;
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x);
        maxY = Math.max(maxY, y);
        mask.set([255, 0, 0, 255], o);
      } else {
        const luma = Math.round(0.299 * a.data[o]! + 0.587 * a.data[o + 1]! + 0.114 * a.data[o + 2]!);
        const faded = 191 + (luma >> 2);
        mask.set([faded, faded, faded, 255], o);
      }
    }
  }
  const total = width * height;
  return {
    diff: {
      comparable: true,
      reason: null,
      width,
      height,
      total_pixels: total,
      differing_pixels: differing,
      ratio: Math.round((differing / total) * 1e6) / 1e6,
      max_delta: maxDelta,
      threshold,
      bbox: differing ? [minX, minY, maxX - minX + 1, maxY - minY + 1] : null,
    },
    mask: { width, height, data: mask },
  };
}

/** Decode both PNGs and diff them; undecodable input is reported as not comparable. */
export function diffPngs(a: Uint8Array, b: Uint8Array, threshold = 0): DiffOutput {
  let left: RgbaImage;
  let right: RgbaImage;
  try {
    left = decodePng(a);
    right = decodePng(b);
  } catch (err) {
    if (!(err instanceof PngError)) throw err;
    return {
      diff: {
        comparable: false,
        reason: `undecodable screenshot: ${err.message}`,
        width: null,
        height: null,
        total_pixels: 0,
        differing_pixels: 0,
        ratio: 1,
        max_delta: 0,
        threshold,
        bbox: null,
      },
      mask: null,
    };
  }
  return diffImages(left, right, threshold);
}
