// SPDX-License-Identifier: Apache-2.0
/**
 * Automatic screenshot masking: blacks out every form field / masked region reported by the
 * content script before the PNG is stored in the capture buffer.
 */
import { base64ToBytes } from "../shared/bundle.js";
import type { Rect } from "./controller.js";

/** Scale CSS-pixel rectangles to image pixels and pad them slightly (focus rings, borders). */
export function scaleRects(rects: Rect[], viewport: { width: number; height: number }, image: { width: number; height: number }): Rect[] {
  const sx = viewport.width > 0 ? image.width / viewport.width : 1;
  const sy = viewport.height > 0 ? image.height / viewport.height : 1;
  const out: Rect[] = [];
  for (const r of rects) {
    const x = Math.max(0, Math.floor((r.x - 2) * sx));
    const y = Math.max(0, Math.floor((r.y - 2) * sy));
    const right = Math.min(image.width, Math.ceil((r.x + r.width + 2) * sx));
    const bottom = Math.min(image.height, Math.ceil((r.y + r.height + 2) * sy));
    if (right > x && bottom > y) out.push({ x, y, width: right - x, height: bottom - y });
  }
  return out;
}

export async function maskPng(dataUrl: string, rects: Rect[], viewport: { width: number; height: number }): Promise<Uint8Array> {
  const comma = dataUrl.indexOf(",");
  if (!dataUrl.startsWith("data:image/png;base64,") || comma < 0) throw new Error("unexpected screenshot format");
  const png = base64ToBytes(dataUrl.slice(comma + 1));
  if (rects.length === 0) return png;
  const bitmap = await createImageBitmap(new Blob([png as Uint8Array<ArrayBuffer>], { type: "image/png" }));
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("2d canvas unavailable");
  ctx.drawImage(bitmap, 0, 0);
  bitmap.close();
  ctx.fillStyle = "#000";
  for (const r of scaleRects(rects, viewport, { width: canvas.width, height: canvas.height })) {
    ctx.fillRect(r.x, r.y, r.width, r.height);
  }
  const blob = await canvas.convertToBlob({ type: "image/png" });
  return new Uint8Array(await blob.arrayBuffer());
}
