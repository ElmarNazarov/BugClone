// SPDX-License-Identifier: Apache-2.0
import "@testing-library/jest-dom/vitest";

import { Blob as NodeBlob, File as NodeFile } from "node:buffer";

import { cleanup } from "@testing-library/react";
import { createElement, type AnchorHTMLAttributes, type ReactNode } from "react";
import { afterAll, afterEach, beforeAll, vi } from "vitest";

import { navigation } from "@/test/navigation";
import { server } from "@/test/server";

vi.mock("next/navigation", async () => {
  const { navigation: nav } = await import("@/test/navigation");
  return {
    useRouter: () => nav.router,
    usePathname: () => nav.pathname,
    useSearchParams: () => new URLSearchParams(nav.search),
    redirect: (href: string) => {
      throw new Error(`redirect:${href}`);
    },
    notFound: () => {
      throw new Error("notFound");
    },
  };
});

// next/link needs the App Router context; unit tests render a plain anchor instead.
vi.mock("@/components/link", () => ({
  AppLink: ({ href, children, ...rest }: { href: string | { pathname?: string }; children?: ReactNode } & Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href">) => {
    const { prefetch: _prefetch, replace: _replace, scroll: _scroll, ...anchor } = rest as Record<string, unknown>;
    return createElement("a", { href: typeof href === "string" ? href : (href.pathname ?? ""), ...anchor }, children);
  },
}));

if (typeof window !== "undefined") {
  // A browser has one FormData/File/Blob implementation; Vitest's jsdom environment mixes jsdom's
  // classes with Node's fetch (which MSW intercepts) and cannot serialise jsdom 31 Blobs. Use the
  // Node classes and Node's own Request consistently so multipart uploads are encoded as a browser
  // would encode them.
  const NodeFormData = (await new Response(new URLSearchParams("probe=1")).formData()).constructor;
  const parent: unknown = Object.getPrototypeOf(globalThis.Request);
  const NodeRequest = typeof parent === "function" && parent.name === "Request" ? parent : globalThis.Request;
  Object.assign(globalThis, { FormData: NodeFormData, File: NodeFile, Blob: NodeBlob, Request: NodeRequest });
}

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));

afterEach(() => {
  cleanup();
  server.resetHandlers();
  navigation.reset();
  if (typeof window === "undefined") return; // server-side suites run in the node environment
  window.sessionStorage.clear();
  document.cookie.split(";").forEach((cookie) => {
    const name = cookie.split("=")[0]?.trim();
    if (name) document.cookie = `${name}=; Max-Age=0; Path=/`;
  });
});

afterAll(() => server.close());
