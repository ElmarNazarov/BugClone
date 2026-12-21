// SPDX-License-Identifier: Apache-2.0
import { describe, expect, test } from "vitest";

import { isSecretKey, redactText, redactUrl, sanitizeErrorMessage, truncate } from "../src/redact.js";

describe("TH-05 / TH-13 URL redaction", () => {
  test("strips userinfo, fragment and secret query values", () => {
    const out = redactUrl("http://alice:s3cret@web:3000/ui/orders/1?token=abc123&page=2&api_key=zzz#access_token=xyz");
    expect(out).not.toContain("alice");
    expect(out).not.toContain("s3cret");
    expect(out).not.toContain("abc123");
    expect(out).not.toContain("zzz");
    expect(out).not.toContain("xyz");
    expect(out).toContain("page=2");
    expect(out).toContain("token=REDACTED");
    expect(out.startsWith("http://web:3000/ui/orders/1?")).toBe(true);
  });

  test("redacts high-entropy values and token-like path segments", () => {
    const jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U";
    const out = redactUrl(`http://web:3000/reset/${"a1".repeat(20)}/done?q=${jwt}`);
    expect(out).toContain("/reset/REDACTED/done");
    expect(out).toContain("q=REDACTED");
    expect(redactUrl("http://web:3000/users/someone%40example.com")).toBe("http://web:3000/users/REDACTED");
  });

  test("keeps ordinary identifiers that the oracle needs", () => {
    expect(redactUrl("http://web:3000/ui/orders/15?tab=items")).toBe("http://web:3000/ui/orders/15?tab=items");
  });

  test("handles data/blob/about and non-URL input", () => {
    expect(redactUrl("data:text/plain;base64,c2VjcmV0")).toBe("data:text/plain;base64,REDACTED");
    expect(redactUrl("blob:http://web:3000/1234")).toBe("blob:REDACTED");
    expect(redactUrl("about:blank")).toBe("about:blank");
    expect(redactUrl("not a url token=abcdef")).toBe("not a url token=REDACTED");
  });

  test("secret key detection", () => {
    for (const k of ["token", "access_token", "API_KEY", "client-secret", "sessionid", "sig", "password"]) {
      expect(isSecretKey(k)).toBe(true);
    }
    for (const k of ["page", "tab", "order_id", "q"]) {
      expect(isSecretKey(k)).toBe(false);
    }
  });
});

describe("TH-13 free text redaction", () => {
  test("masks emails, bearer tokens, key=value secrets and long hex", () => {
    const text =
      "Auth failed for buyer@example.com with Bearer abcdefghijklmnop1234; password=hunter2; id " + "f".repeat(40);
    const out = redactText(text);
    expect(out).not.toContain("buyer@example.com");
    expect(out).not.toContain("abcdefghijklmnop1234");
    expect(out).not.toContain("hunter2");
    expect(out).not.toContain("f".repeat(40));
    expect(out).toContain("[email]");
    expect(out).toContain("Bearer REDACTED");
    expect(out).toContain("password=REDACTED");
  });

  test("redacts URLs embedded in console messages", () => {
    expect(redactText("GET http://web:3000/api?token=abc 500")).toBe("GET http://web:3000/api?token=REDACTED 500");
  });

  test("error messages keep only the first line, without ANSI codes, bounded", () => {
    const err = new Error("\u001b[31mlocator.click: Timeout 100ms exceeded.\u001b[39m\nCall log:\n  - fill secret-value");
    expect(sanitizeErrorMessage(err)).toBe("locator.click: Timeout 100ms exceeded.");
    expect(sanitizeErrorMessage("x".repeat(1000), 50).length).toBe(50);
    expect(sanitizeErrorMessage({})).toBe("unknown error");
  });

  test("truncate marks truncation", () => {
    expect(truncate("abc", 10)).toEqual({ text: "abc", truncated: false });
    expect(truncate("abcdef", 4)).toEqual({ text: "abc…", truncated: true });
  });
});
