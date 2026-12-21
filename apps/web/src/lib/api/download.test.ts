// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";

import { proxiedDownloadHref } from "@/lib/api/download";

describe("download links (NFR-25 short-lived signed downloads, TH-07)", () => {
  it("NFR-25: rewrites API download links to the same-origin proxy and keeps the signature", () => {
    expect(proxiedDownloadHref("http://127.0.0.1:7460/api/v1/artifacts/art_1/download?sig=abc&exp=9")).toBe(
      "/api/proxy/artifacts/art_1/download?sig=abc&exp=9",
    );
    expect(proxiedDownloadHref("/api/v1/artifacts/art_2/download?sig=x")).toBe("/api/proxy/artifacts/art_2/download?sig=x");
  });

  it("TH-04: refuses links that do not point at the artifact download route", () => {
    expect(proxiedDownloadHref("https://evil.example/steal")).toBeNull();
    expect(proxiedDownloadHref("http://api/api/v1/admin/workers")).toBeNull();
    expect(proxiedDownloadHref("http://api/api/v1/artifacts/a/b/download")).toBeNull();
    expect(proxiedDownloadHref("http://[invalid")).toBeNull();
  });
});
