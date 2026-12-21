// SPDX-License-Identifier: Apache-2.0
/**
 * Masked DOM snapshot of the visible page (§12.2, FT-07). The serializer walks the live DOM and
 * emits sanitized HTML directly (no clone with live values):
 *  - scripts, event-handler attributes, iframes/embeds/canvas/media and hidden inputs are dropped;
 *  - form state is never serialized: input values, textarea contents, `checked`/`selected` and
 *    contenteditable text are masked;
 *  - text and attribute values are masked for emails, long numbers and tokens;
 *  - URLs are redacted (secret query params stripped; other origins reduced to their origin);
 *  - elements that are not rendered are skipped when the engine supports `checkVisibility`;
 *  - output is bounded (`maxBytes`).
 */
import { LIMITS } from "./types.js";
import { maskText, redactUrl, type RedactionCounter } from "./redact.js";

export interface DomSnapshotOptions {
  allowlist: readonly string[];
  maxBytes?: number;
  /** Return false for elements that are not rendered. Defaults to `Element.checkVisibility`. */
  isVisible?: (el: Element) => boolean;
  count?: RedactionCounter;
}

export interface DomSnapshot {
  html: string;
  truncated: boolean;
  stats: {
    elements: number;
    elements_dropped: number;
    inputs_masked: number;
    attributes_dropped: number;
  };
}

const DROP_TAGS = new Set(["script", "noscript", "template", "base", "object", "embed", "applet", "frame", "frameset", "param"]);
const PLACEHOLDER_TAGS = new Set(["iframe", "canvas", "video", "audio", "picture", "svg"]);
const VOID_TAGS = new Set(["area", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
const URL_ATTRS = new Set(["href", "src", "action", "formaction", "poster", "cite", "data", "background", "longdesc"]);
const TEXT_ATTRS = new Set(["title", "alt", "placeholder", "aria-label", "aria-description", "aria-valuetext", "label", "summary"]);
const SAFE_ATTRS = new Set([
  "id",
  "class",
  "style",
  "role",
  "type",
  "name",
  "for",
  "lang",
  "dir",
  "hidden",
  "disabled",
  "readonly",
  "required",
  "colspan",
  "rowspan",
  "width",
  "height",
  "rel",
  "media",
  "charset",
  "tabindex",
  "aria-hidden",
  "aria-expanded",
  "aria-disabled",
  "aria-invalid",
  "aria-current",
  "aria-live",
  "aria-labelledby",
  "aria-describedby",
  "aria-controls",
  "aria-haspopup",
  "aria-level",
  "aria-modal",
  "aria-pressed",
  "aria-sort",
  "scope",
  "headers",
  "maxlength",
  "minlength",
  "min",
  "max",
  "step",
  "pattern",
  "autocomplete",
  "inputmode",
  "multiple",
  "size",
  "start",
  "reversed",
  "open",
  "datetime",
  "draggable",
  "spellcheck",
  "translate",
  "loading",
  "decoding",
  "viewbox",
]);

function escapeText(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function escapeAttr(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function defaultIsVisible(el: Element): boolean {
  const fn = (el as Element & { checkVisibility?: (o?: object) => boolean }).checkVisibility;
  if (typeof fn !== "function") return true;
  try {
    return fn.call(el, { checkVisibilityCSS: true });
  } catch {
    return true;
  }
}

class Writer {
  parts: string[] = [];
  size = 0;
  truncated = false;
  constructor(private readonly max: number) {}
  push(s: string): boolean {
    if (this.truncated) return false;
    if (this.size + s.length > this.max) {
      this.truncated = true;
      return false;
    }
    this.parts.push(s);
    this.size += s.length;
    return true;
  }
}

export function serializeDom(doc: Document, opts: DomSnapshotOptions): DomSnapshot {
  const max = opts.maxBytes ?? LIMITS.domSnapshotBytes;
  const count = opts.count ?? (() => undefined);
  const isVisible = opts.isVisible ?? defaultIsVisible;
  const w = new Writer(max - 64);
  const stats = { elements: 0, elements_dropped: 0, inputs_masked: 0, attributes_dropped: 0 };
  const lang = doc.documentElement?.getAttribute("lang");
  w.push("<!DOCTYPE html>\n");
  w.push(lang ? `<html lang="${escapeAttr(lang)}">` : "<html>");

  const maskedDepth = { n: 0 };

  const serializeAttrs = (el: Element, tag: string, inHead: boolean): string => {
    const out: string[] = [];
    const type = (el.getAttribute("type") ?? "").toLowerCase();
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      const value = attr.value;
      if (name.startsWith("on") || name === "srcdoc" || name === "srcset" || name === "nonce" || name === "integrity") {
        stats.attributes_dropped += 1;
        continue;
      }
      if (name === "value") {
        if (tag === "input" && ["button", "submit", "reset"].includes(type)) {
          out.push(` value="${escapeAttr(maskText(value, count))}"`);
        } else if (tag === "option" || tag === "param" || tag === "li" || tag === "meter" || tag === "progress") {
          out.push(` value="${escapeAttr(maskText(value, count))}"`);
        } else {
          stats.inputs_masked += 1;
          count("input_value");
        }
        continue;
      }
      if (name === "checked" || name === "selected") {
        count("form_state");
        continue;
      }
      if (URL_ATTRS.has(name)) {
        if (/^\s*javascript:/i.test(value)) {
          out.push(` ${name}="#"`);
          continue;
        }
        let absolute: string;
        try {
          absolute = new URL(value, doc.baseURI || "about:blank").toString();
        } catch {
          stats.attributes_dropped += 1;
          continue;
        }
        out.push(` ${name}="${escapeAttr(redactUrl(absolute, opts.allowlist, count).url)}"`);
        continue;
      }
      if (TEXT_ATTRS.has(name) || name.startsWith("data-") || name.startsWith("aria-")) {
        if (SAFE_ATTRS.has(name) && !name.startsWith("data-")) {
          out.push(` ${name}="${escapeAttr(value)}"`);
        } else {
          out.push(` ${name}="${escapeAttr(maskText(value, count))}"`);
        }
        continue;
      }
      if (inHead && tag === "meta" && (name === "content" || name === "name" || name === "property" || name === "http-equiv")) {
        out.push(` ${name}="${escapeAttr(maskText(value, count))}"`);
        continue;
      }
      if (SAFE_ATTRS.has(name)) {
        const masked = name === "id" || name === "class" || name === "name" || name === "style";
        out.push(` ${name}="${escapeAttr(masked ? maskText(value, count) : value)}"`);
        continue;
      }
      stats.attributes_dropped += 1;
    }
    return out.join("");
  };

  const walk = (node: Node, inHead: boolean): void => {
    if (w.truncated) return;
    if (node.nodeType === 3) {
      const parentTag = node.parentElement?.tagName.toLowerCase() ?? "";
      const text = node.nodeValue ?? "";
      if (parentTag === "style") {
        w.push(text.replace(/<\/style/gi, "<\\/style"));
      } else if (maskedDepth.n > 0) {
        if (text.trim()) w.push("[masked]");
      } else {
        w.push(escapeText(maskText(text, count)));
      }
      return;
    }
    if (node.nodeType !== 1) return; // comments, processing instructions
    const el = node as Element;
    const tag = el.tagName.toLowerCase();
    stats.elements += 1;
    if (DROP_TAGS.has(tag)) {
      stats.elements_dropped += 1;
      return;
    }
    const type = (el.getAttribute("type") ?? "").toLowerCase();
    if (tag === "input" && type === "hidden") {
      stats.elements_dropped += 1;
      stats.inputs_masked += 1;
      count("hidden_input");
      return;
    }
    if (tag === "link" && !/stylesheet/i.test(el.getAttribute("rel") ?? "")) {
      stats.elements_dropped += 1;
      return;
    }
    if (tag === "meta" && !el.hasAttribute("charset") && el.getAttribute("name") !== "viewport") {
      stats.elements_dropped += 1;
      return;
    }
    const head = inHead || tag === "head";
    if (!head && tag !== "body" && tag !== "html" && !isVisible(el)) {
      stats.elements_dropped += 1;
      return;
    }
    if (PLACEHOLDER_TAGS.has(tag)) {
      stats.elements_dropped += 1;
      w.push(`<div data-bugclone-omitted="${tag}"></div>`);
      return;
    }
    if (tag === "html") {
      for (const child of Array.from(el.childNodes)) walk(child, false);
      return;
    }
    if (!w.push(`<${tag}${serializeAttrs(el, tag, head)}>`)) return;
    if (VOID_TAGS.has(tag)) return;
    const masksContent =
      tag === "textarea" ||
      el.getAttribute("contenteditable") === "" ||
      el.getAttribute("contenteditable") === "true" ||
      el.hasAttribute("data-bugclone-mask") ||
      el.hasAttribute("data-private");
    if (tag === "textarea") {
      if ((el as HTMLTextAreaElement).value || el.textContent) {
        stats.inputs_masked += 1;
        count("input_value");
        w.push("[masked]");
      }
      w.push("</textarea>");
      return;
    }
    if (masksContent) {
      maskedDepth.n += 1;
      count("masked_region");
    }
    for (const child of Array.from(el.childNodes)) walk(child, head);
    if (masksContent) maskedDepth.n -= 1;
    w.push(`</${tag}>`);
  };

  if (doc.documentElement) walk(doc.documentElement, false);
  const truncated = w.truncated;
  let html = w.parts.join("");
  if (truncated) {
    html += "\n<!-- bugclone: snapshot truncated -->";
  } else {
    html += "</html>\n";
  }
  return { html, truncated, stats };
}

/** Bounding boxes (CSS px, viewport coordinates) of regions that must be blacked out in screenshots. */
export function sensitiveRects(doc: Document): { x: number; y: number; width: number; height: number }[] {
  const out: { x: number; y: number; width: number; height: number }[] = [];
  const nodes = doc.querySelectorAll(
    "input:not([type=hidden]):not([type=button]):not([type=submit]):not([type=reset]):not([type=checkbox]):not([type=radio]),textarea,select,[contenteditable=''],[contenteditable=true],[data-bugclone-mask],[data-private]",
  );
  for (const el of Array.from(nodes)) {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    out.push({ x: Math.floor(r.left), y: Math.floor(r.top), width: Math.ceil(r.width), height: Math.ceil(r.height) });
    if (out.length >= 500) break;
  }
  return out;
}
