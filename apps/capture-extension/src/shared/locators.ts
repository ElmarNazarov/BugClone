// SPDX-License-Identifier: Apache-2.0
/**
 * Locator candidates for a user step, strongest first (FR-23: role/testid preferred, text/css as
 * fallback). Format matches the BugClone Selector DSL so the planner can turn them into UiSteps:
 * `testid=...`, `role=button[name="..."]`, `text="..."`, `css=...`. Names and texts are masked,
 * never contain input values, and are length-bounded.
 */
import { LIMITS } from "./types.js";
import { maskText, truncate, type RedactionCounter } from "./redact.js";

const TESTID_ATTRS = ["data-testid", "data-test-id", "data-test", "data-qa", "data-cy"];

const IMPLICIT_ROLES: Record<string, string> = {
  button: "button",
  a: "link",
  select: "combobox",
  textarea: "textbox",
  h1: "heading",
  h2: "heading",
  h3: "heading",
  h4: "heading",
  h5: "heading",
  h6: "heading",
  nav: "navigation",
  main: "main",
  form: "form",
  table: "table",
  img: "img",
  li: "listitem",
  ul: "list",
  ol: "list",
  dialog: "dialog",
};

const INPUT_ROLES: Record<string, string> = {
  button: "button",
  submit: "button",
  reset: "button",
  image: "button",
  checkbox: "checkbox",
  radio: "radio",
  range: "slider",
  number: "spinbutton",
  search: "searchbox",
  email: "textbox",
  tel: "textbox",
  text: "textbox",
  url: "textbox",
  "": "textbox",
};

export function implicitRole(el: Element): string | null {
  const explicit = el.getAttribute("role");
  if (explicit) return explicit.split(/\s+/)[0] ?? null;
  const tag = el.tagName.toLowerCase();
  if (tag === "a") return el.hasAttribute("href") ? "link" : null;
  if (tag === "input") {
    const type = (el.getAttribute("type") ?? "").toLowerCase();
    return INPUT_ROLES[type] ?? null;
  }
  return IMPLICIT_ROLES[tag] ?? null;
}

function collapse(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** Accessible-name approximation that never reads an input's current value. */
export function accessibleName(el: Element): string {
  const label = el.getAttribute("aria-label");
  if (label) return collapse(label);
  const labelledBy = el.getAttribute("aria-labelledby");
  if (labelledBy) {
    const doc = el.ownerDocument;
    const text = labelledBy
      .split(/\s+/)
      .map((id) => doc.getElementById(id)?.textContent ?? "")
      .join(" ");
    if (collapse(text)) return collapse(text);
  }
  const tag = el.tagName.toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") {
    const type = (el.getAttribute("type") ?? "").toLowerCase();
    if (tag === "input" && ["button", "submit", "reset"].includes(type)) {
      return collapse(el.getAttribute("value") ?? "");
    }
    const id = el.getAttribute("id");
    if (id) {
      const lbl = el.ownerDocument.querySelector(`label[for="${cssEscape(id)}"]`);
      if (lbl?.textContent) return collapse(lbl.textContent);
    }
    const wrapping = el.closest("label");
    if (wrapping) {
      // label text without the control's own text
      const clone = wrapping.cloneNode(true) as Element;
      clone.querySelectorAll("input,textarea,select").forEach((c) => c.remove());
      if (collapse(clone.textContent ?? "")) return collapse(clone.textContent ?? "");
    }
    return collapse(el.getAttribute("placeholder") ?? el.getAttribute("title") ?? "");
  }
  if (tag === "img") return collapse(el.getAttribute("alt") ?? "");
  // name from content only for roles that allow it (a form or list is not named by its text)
  const role = implicitRole(el);
  if (role && !NAME_FROM_CONTENT.has(role)) return "";
  return collapse((el as HTMLElement).innerText ?? el.textContent ?? "");
}

const NAME_FROM_CONTENT = new Set([
  "button",
  "link",
  "heading",
  "tab",
  "menuitem",
  "menuitemcheckbox",
  "menuitemradio",
  "option",
  "checkbox",
  "radio",
  "switch",
  "cell",
  "columnheader",
  "rowheader",
  "treeitem",
  "tooltip",
  "listitem",
]);

export function cssEscape(value: string): string {
  return value.replace(/["\\]/g, "\\$&").replace(/[\n\r]/g, " ");
}

function isStableId(id: string): boolean {
  // Reject generated ids (react-select-3-input, :r1:, ember123, long hashes).
  return /^[A-Za-z][A-Za-z0-9_-]{0,60}$/.test(id) && !/\d{3,}/.test(id) && !/^(ember|react|mui|radix|headlessui)/i.test(id);
}

/** Short structural CSS path (max 4 levels) anchored at the nearest stable id. */
export function cssPath(el: Element): string {
  const parts: string[] = [];
  let cur: Element | null = el;
  while (cur && parts.length < 4 && cur.tagName.toLowerCase() !== "html") {
    const tag = cur.tagName.toLowerCase();
    const id = cur.getAttribute("id");
    if (id && isStableId(id)) {
      parts.unshift(`#${id}`);
      break;
    }
    let part = tag;
    const parent: Element | null = cur.parentElement;
    if (parent) {
      const same = Array.from(parent.children).filter((c) => c.tagName === cur!.tagName);
      if (same.length > 1) part += `:nth-of-type(${same.indexOf(cur) + 1})`;
    }
    parts.unshift(part);
    cur = parent;
  }
  return parts.join(" > ");
}

export function locatorCandidates(el: Element, count?: RedactionCounter): string[] {
  const out: string[] = [];
  const bound = (s: string) => truncate(s, LIMITS.locatorChars);
  for (const attr of TESTID_ATTRS) {
    const v = el.getAttribute(attr);
    if (v) {
      out.push(bound(`testid=${v}`));
      break;
    }
  }
  const role = implicitRole(el);
  if (role) {
    const name = truncate(maskText(accessibleName(el), count), 80);
    out.push(bound(name ? `role=${role}[name="${cssEscape(name)}"]` : `role=${role}`));
  }
  const tag = el.tagName.toLowerCase();
  if (["button", "a", "summary", "label"].includes(tag) || role === "button" || role === "link" || role === "tab") {
    const text = truncate(maskText(collapse((el as HTMLElement).innerText ?? el.textContent ?? ""), count), 60);
    if (text) out.push(bound(`text="${cssEscape(text)}"`));
  }
  const id = el.getAttribute("id");
  if (id && isStableId(id)) out.push(bound(`css=#${id}`));
  const path = cssPath(el);
  if (path && !out.includes(`css=${path}`)) out.push(bound(`css=${path}`));
  return [...new Set(out)].slice(0, LIMITS.locatorCandidates);
}

/** The element a user step is attributed to: the closest interactive ancestor of the event target. */
export function interactiveTarget(target: EventTarget | null): Element | null {
  if (!target || !(target as Element).closest) return null;
  const el = target as Element;
  return (
    el.closest(
      "button,a[href],input,select,textarea,summary,label,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=option],[data-testid],[data-test-id],[data-test],[data-qa],[data-cy]",
    ) ?? el
  );
}
