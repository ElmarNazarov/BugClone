// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { sensitiveRects, serializeDom } from "../src/shared/dom.js";

const ORIGIN = "https://app.example.test";

function load(html: string): Document {
  // a detached parsed document: nothing is fetched or executed
  return new DOMParser().parseFromString(`<!DOCTYPE html><html>${html}</html>`, "text/html");
}

function snap(html: string, opts: Partial<Parameters<typeof serializeDom>[1]> = {}) {
  const counts: Record<string, number> = {};
  const r = serializeDom(load(html), {
    allowlist: [ORIGIN],
    isVisible: () => true,
    count: (k, n = 1) => {
      counts[k] = (counts[k] ?? 0) + n;
    },
    ...opts,
  });
  return { ...r, counts };
}

describe("[FR-06] FT-07 TH-05 §12.2 masked DOM snapshot", () => {
  it("never serializes form values or form state", () => {
    const html = `<head></head><body>
      <input id="name" type="text" value="Alice Example">
      <input type="password" value="hunter2">
      <input type="hidden" name="csrf" value="tok-secret-123">
      <input type="checkbox" checked>
      <select><option value="de" selected>Germany</option></select>
      <textarea>private note</textarea>
      <input type="submit" value="Save">
    </body>`;
    const { html: out, stats, counts } = snap(html);
    expect(out).not.toContain("Alice Example");
    expect(out).not.toContain("hunter2");
    expect(out).not.toContain("tok-secret-123");
    expect(out).not.toContain("csrf");
    expect(out).not.toContain("private note");
    expect(out).not.toMatch(/\bchecked\b/);
    expect(out).not.toMatch(/\bselected\b/);
    expect(out).toContain('value="Save"');
    expect(out).toContain("<textarea>[masked]</textarea>");
    expect(stats.inputs_masked).toBeGreaterThanOrEqual(4);
    expect(counts.form_state).toBe(2);
  });

  it("masks live input values set by script (not only attributes)", () => {
    const doc = load(`<body><input id="q" type="text"><textarea id="t"></textarea></body>`);
    (doc.getElementById("q") as HTMLInputElement).value = "typed@example.com";
    (doc.getElementById("t") as HTMLTextAreaElement).value = "typed text";
    const out = serializeDom(doc, { allowlist: [ORIGIN], isVisible: () => true }).html;
    expect(out).not.toContain("typed");
    expect(out).toContain('<textarea id="t">[masked]</textarea>');
  });

  it("drops scripts, event handlers, srcdoc/srcset and javascript: URLs", () => {
    const { html: out, stats } = snap(`<head><script>var secret = 1</script></head><body>
      <a href="javascript:alert(1)" onclick="steal()">x</a>
      <img src="/a.png" srcset="/b.png 2x" onerror="steal()">
      <noscript>no</noscript><template><p>t</p></template>
      <!-- a comment with alice@example.com -->
    </body>`);
    expect(out).not.toContain("secret");
    expect(out).not.toContain("onclick");
    expect(out).not.toContain("onerror");
    expect(out).not.toContain("srcset");
    expect(out).not.toContain("javascript:");
    expect(out).not.toContain("alice@example.com");
    expect(out).not.toContain("<noscript");
    expect(out).toContain('href="#"');
    expect(stats.attributes_dropped).toBeGreaterThanOrEqual(3);
  });

  it("masks emails and long numbers in text and attributes", () => {
    const { html: out } = snap(`<body><p title="mail bob@example.com">Customer 12345678 - carol@example.com</p>
      <div data-user="dave@example.com">x</div></body>`);
    expect(out).not.toMatch(/bob@|carol@|dave@|12345678/);
    expect(out).toContain("[email]");
    expect(out).toContain("[number]");
  });

  it("masks contenteditable and explicitly private regions entirely", () => {
    const { html: out } = snap(`<body><div contenteditable="true">draft <b>reply</b></div>
      <section data-bugclone-mask><p>Balance 1,000 EUR</p></section><p>public</p></body>`);
    expect(out).not.toContain("draft");
    expect(out).not.toContain("Balance");
    expect(out).toContain("[masked]");
    expect(out).toContain("public");
  });

  it("redacts URLs: secret params stripped, other origins reduced", () => {
    const { html: out } = snap(`<body>
      <a href="${ORIGIN}/reset?token=abc123&step=2">reset</a>
      <img src="https://cdn.other.test/u/12345/avatar.png?sig=zzz">
      <form action="/login?session=s1"></form></body>`);
    expect(out).toContain(`href="${ORIGIN}/reset?step=2"`);
    expect(out).toContain('src="https://cdn.other.test"');
    expect(out).not.toContain("abc123");
    expect(out).not.toContain("session=s1");
  });

  it("replaces iframes, canvas and media with placeholders", () => {
    const { html: out } = snap(`<body><iframe srcdoc="&lt;p&gt;frame secret&lt;/p&gt;" name="embed-secret" title="payments frame"></iframe><canvas></canvas><video src="/v.mp4"></video></body>`);
    expect(out).toContain('data-bugclone-omitted="iframe"');
    expect(out).toContain('data-bugclone-omitted="canvas"');
    expect(out).toContain('data-bugclone-omitted="video"');
    expect(out).not.toContain("embed-secret");
    expect(out).not.toContain("frame secret");
    expect(out).not.toContain("payments frame");
  });

  it("skips invisible elements and escapes markup in text", () => {
    const { html: out } = snap(`<body><p id="shown">a &lt;b&gt; c</p><p class="gone">hidden text</p></body>`, {
      isVisible: (el) => !el.classList.contains("gone"),
    });
    expect(out).toContain("a &lt;b&gt; c");
    expect(out).not.toContain("hidden text");
  });

  it("bounds the snapshot size and marks truncation", () => {
    const big = `<body>${"<p>lorem ipsum dolor</p>".repeat(5000)}</body>`;
    const { html: out, truncated } = snap(big, { maxBytes: 4096 });
    expect(truncated).toBe(true);
    expect(out.length).toBeLessThanOrEqual(4096 + 64);
    expect(out).toContain("snapshot truncated");
  });

  it("reports sensitive rectangles for screenshot masking", () => {
    const doc = load(`<body><input id="a" type="text"><input type="checkbox"><div data-private id="p">x</div><p>t</p></body>`);
    const rect = (x: number, y: number) => ({ left: x, top: y, width: 100, height: 20, right: x + 100, bottom: y + 20, x, y, toJSON: () => ({}) });
    (doc.getElementById("a") as HTMLElement).getBoundingClientRect = () => rect(10, 20) as DOMRect;
    (doc.getElementById("p") as HTMLElement).getBoundingClientRect = () => rect(30, 40) as DOMRect;
    expect(sensitiveRects(doc)).toEqual([
      { x: 10, y: 20, width: 100, height: 20 },
      { x: 30, y: 40, width: 100, height: 20 },
    ]);
  });
});
