// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { isSecretParam, isSensitiveField, maskText, redactUrl, truncate } from "../src/shared/redact.js";

const ORIGIN = "https://app.example.test";

function counter() {
  const counts: Record<string, number> = {};
  const count = (k: string, n = 1) => {
    counts[k] = (counts[k] ?? 0) + n;
  };
  return { counts, count };
}

describe("FT-07 TH-05 §12.2 maskText", () => {
  it("masks emails, long numbers, tokens and key=value secrets", () => {
    const { counts, count } = counter();
    const out = maskText(
      "user alice.smith@example.com card 4111 1111 1111 1111 acct 12345678 password=hunter2 Bearer abcdefghijklmnop tok eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
      count,
    );
    expect(out).not.toContain("alice.smith");
    expect(out).not.toContain("4111");
    expect(out).not.toContain("12345678");
    expect(out).not.toContain("hunter2");
    expect(out).not.toContain("abcdefghijklmnop");
    expect(out).not.toContain("eyJhbGci");
    expect(out).toContain("[email]");
    expect(out).toContain("[number]");
    expect(out).toContain("password=[secret]");
    expect(out).toContain("Bearer [token]");
    expect(counts.email).toBe(1);
    expect(counts.long_number).toBeGreaterThanOrEqual(2);
  });

  it("keeps dates, times, prices and short numbers readable", () => {
    const text = "Order 42 on 2026-12-20 at 10:15 costs 1234.56 EUR (qty 3)";
    expect(maskText(text)).toBe(text);
  });

  it("masks phone numbers grouped by spaces or dashes", () => {
    expect(maskText("call +49 151 2345 6789 now")).not.toMatch(/2345/);
    expect(maskText("call 555-123-4567 now")).not.toMatch(/4567/);
  });

  it("masks long random tokens but keeps ordinary words", () => {
    const out = maskText("session a8f3k2m9q7x1z5c4v6b8n0p2 failed for widget-component");
    expect(out).toContain("[token]");
    expect(out).toContain("widget-component");
  });

  it("strips secret query values from URLs embedded in text", () => {
    const out = maskText("GET https://api.example.test/v1/items?token=s3cr3t&page=2 failed");
    expect(out).not.toContain("s3cr3t");
    expect(out).toContain("https://api.example.test/v1/items");
  });
});

describe("FT-07 TH-05 redactUrl", () => {
  it("strips secret query params entirely and masks other values", () => {
    const { counts, count } = counter();
    const r = redactUrl(`${ORIGIN}/orders/123?access_token=abc&api_key=k&q=alice@example.com&page=2#frag`, [ORIGIN], count);
    expect(r.url).toBe(`${ORIGIN}/orders/123?q=%5Bemail%5D&page=2`);
    expect(r.pattern).toBe(`${ORIGIN}/orders/:id`);
    expect(r.crossOrigin).toBe(false);
    expect(counts["query_param:access_token"]).toBe(1);
    expect(counts["query_param:api_key"]).toBe(1);
    expect(counts.url_fragment).toBe(1);
  });

  it("reduces cross-origin URLs to their origin", () => {
    const r = redactUrl("https://tracker.other.test/pixel?uid=123456789&email=a@b.co", [ORIGIN]);
    expect(r).toMatchObject({ url: "https://tracker.other.test", pattern: "https://tracker.other.test", crossOrigin: true });
  });

  it("drops userinfo and masks email/token path segments", () => {
    const { counts, count } = counter();
    const r = redactUrl(`https://user:pw@app.example.test/users/alice@example.com/keys/A1b2C3d4E5f6G7h8I9j0K1l2M3`, [ORIGIN], count);
    expect(r.url).not.toContain("user:pw");
    expect(r.url).not.toContain("alice");
    expect(r.url).toContain("[email]");
    expect(r.url).toContain("[token]");
    expect(counts.url_credentials).toBe(1);
  });

  it("handles data:, blob:, non-http and invalid URLs without leaking content", () => {
    expect(redactUrl("data:text/plain;base64,c2VjcmV0", [ORIGIN]).url).toBe("data:[inline]");
    expect(redactUrl(`blob:${ORIGIN}/0f0e`, [ORIGIN]).url).toBe("blob:[inline]");
    expect(redactUrl("chrome-extension://abc/page.html", [ORIGIN]).url).toBe("chrome-extension:[non-http]");
    expect(redactUrl("not a url", [ORIGIN]).url).toBe("[invalid-url]");
  });

  it("templates numeric, uuid and hash path segments", () => {
    const r = redactUrl(`${ORIGIN}/a/42/b/550e8400-e29b-41d4-a716-446655440000/c/deadbeefcafe1234`, [ORIGIN]);
    expect(r.pattern).toBe(`${ORIGIN}/a/:id/b/:id/c/:id`);
  });

  it("recognises secret parameter names", () => {
    for (const k of ["token", "access_token", "X-Api-Key", "client_secret", "sessionid", "code", "state", "sig"]) {
      expect(isSecretParam(k)).toBe(true);
    }
    for (const k of ["page", "q", "sort", "lang"]) expect(isSecretParam(k)).toBe(false);
  });
});

describe("§12.2 isSensitiveField", () => {
  const field = (tag: string, attrs: Record<string, string>) => ({
    tagName: tag.toUpperCase(),
    getAttribute: (n: string) => attrs[n] ?? null,
  });

  it("blocks password, OTP, payment and identity fields", () => {
    expect(isSensitiveField(field("input", { type: "password" }))).toBe(true);
    expect(isSensitiveField(field("input", { autocomplete: "one-time-code" }))).toBe(true);
    expect(isSensitiveField(field("input", { autocomplete: "cc-number" }))).toBe(true);
    expect(isSensitiveField(field("input", { name: "cardNumber" }))).toBe(true);
    expect(isSensitiveField(field("input", { id: "ssn" }))).toBe(true);
    expect(isSensitiveField(field("input", { "aria-label": "Security code" }))).toBe(true);
    expect(isSensitiveField(field("div", { "data-private": "" }))).toBe(true);
    expect(isSensitiveField(field("input", { name: "pinCode" }))).toBe(true);
    expect(isSensitiveField(field("input", { id: "user_pin" }))).toBe(true);
  });

  it("allows ordinary fields", () => {
    expect(isSensitiveField(field("input", { type: "text", name: "title" }))).toBe(false);
    expect(isSensitiveField(field("select", { name: "country" }))).toBe(false);
    expect(isSensitiveField(field("input", { name: "shippingAddress" }))).toBe(false);
    expect(isSensitiveField(field("input", { id: "spinner-count" }))).toBe(false);
  });
});

describe("truncate", () => {
  it("bounds text with an ellipsis", () => {
    expect(truncate("abcdef", 4)).toBe("abc…");
    expect(truncate("abc", 4)).toBe("abc");
  });
});
