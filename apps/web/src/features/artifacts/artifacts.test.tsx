// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { guessRole } from "@/features/artifacts/artifact-upload";
import { ArtifactsView } from "@/features/artifacts/artifacts-view";
import { makeArtifact, makeProject } from "@/test/fixtures";
import { renderInProject } from "@/test/render";
import { navigation } from "@/test/navigation";
import { api, envelope, http, HttpResponse, page, readMultipart, server } from "@/test/server";

const emptyListing = () => http.get(api("projects/prj_demo/artifacts"), () => page([]));

describe("artifact upload (FR-03, FR-04, FR-05)", () => {
  it("FR-03: guesses evidence roles from file names and media types", () => {
    expect(guessRole({ name: "shot.png", type: "image/png" })).toBe("screenshot");
    expect(guessRole({ name: "session.har", type: "" })).toBe("har");
    expect(guessRole({ name: "x.bugclone-evidence.json", type: "application/json" })).toBe("evidence_bundle");
    expect(guessRole({ name: "dump.sql", type: "" })).toBe("schema_dump");
    expect(guessRole({ name: "notes.bin", type: "" })).toBe("other");
  });

  it("FR-05: uploads into quarantine and shows validation + privacy scan status as it settles", async () => {
    let uploaded: { role: string | undefined; name: string | null | undefined; body: string | undefined; key: string | null } | null = null;
    let polls = 0;
    server.use(
      emptyListing(),
      http.post(api("projects/prj_demo/artifacts"), async ({ request }) => {
        const key = request.headers.get("idempotency-key");
        const form = await readMultipart(request);
        uploaded = { role: form.role?.value, name: form.file?.filename, body: form.file?.value, key };
        return HttpResponse.json(makeArtifact({ id: "art_new", original_name: "trace.har", role: "har", status: "QUARANTINED" }), { status: 201 });
      }),
      http.get(api("artifacts/art_new"), () => {
        polls += 1;
        return HttpResponse.json(
          makeArtifact({
            id: "art_new",
            original_name: "trace.har",
            role: "har",
            status: "VALIDATED",
            sanitized_artifact_id: "art_clean",
            scan: { findings_count: 2, finding_kinds: ["bearer_token", "email"], blocked_external: true, truncated: true, notes: [] },
          }),
        );
      }),
    );
    const user = userEvent.setup();
    renderInProject(<ArtifactsView />, makeProject());
    const input = await screen.findByLabelText("Files");
    await user.upload(input, new File(['{"log":{}}'], "trace.har", { type: "application/json" }));
    expect(screen.getByRole("combobox", { name: "Role" })).toHaveValue("har");
    await user.click(screen.getByRole("button", { name: "Upload" }));

    const table = await screen.findByRole("table", { name: "Project artifacts" });
    expect(within(table).getByText("Quarantined")).toBeInTheDocument();
    expect(uploaded).toMatchObject({ role: "har", name: "trace.har", body: '{"log":{}}' });
    expect(uploaded!.key).toBeTruthy();

    await waitFor(() => expect(within(table).getByText("Validated")).toBeInTheDocument(), { timeout: 4000 });
    expect(polls).toBeGreaterThan(0);
    expect(within(table).getByText("2 privacy finding(s): bearer_token, email")).toBeInTheDocument();
    expect(within(table).getByText("Scan truncated")).toBeInTheDocument();
    expect(within(table).getByText("Redacted copy: art_clean")).toBeInTheDocument();
    expect(JSON.parse(window.sessionStorage.getItem("bc_recent_artifacts:prj_demo") ?? "[]")).toEqual(["art_new"]);
  });

  it("FR-03: rejected uploads surface the API error (e.g. size limit)", async () => {
    server.use(emptyListing(), http.post(api("projects/prj_demo/artifacts"), () => envelope(413, "PAYLOAD_TOO_LARGE", "File exceeds 100 MiB")));
    const user = userEvent.setup();
    renderInProject(<ArtifactsView />, makeProject());
    await user.upload(await screen.findByLabelText("Files"), new File(["x"], "big.png", { type: "image/png" }));
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByText("The upload exceeds the size limit.")).toBeInTheDocument();
    expect(screen.getByText("File exceeds 100 MiB")).toBeInTheDocument();
  });

  it("FR-04: looks up an artifact by id when the API has no listing route (session fallback)", async () => {
    server.use(
      http.get(api("projects/prj_demo/artifacts"), () => envelope(404, "NOT_FOUND", "Not Found")),
      http.get(api("artifacts/art_7"), () => HttpResponse.json(makeArtifact({ id: "art_7", original_name: "invoice.pdf" }))),
    );
    const user = userEvent.setup();
    renderInProject(<ArtifactsView />, makeProject());
    expect(await screen.findByText(/no project-wide artifact listing/i)).toBeInTheDocument();
    await user.type(await screen.findByLabelText("Artifact ID"), "art_7");
    await user.click(screen.getByRole("button", { name: "Look up" }));
    expect(await screen.findByText("invoice.pdf")).toBeInTheDocument();
  });

  it("FR-04: lists project artifacts with server-side filters kept in the URL", async () => {
    const queries: string[] = [];
    server.use(
      http.get(api("projects/prj_demo/artifacts"), ({ request }) => {
        const url = new URL(request.url);
        queries.push(url.search);
        const role = url.searchParams.get("role");
        return page(
          role === "har"
            ? [makeArtifact({ id: "art_h", role: "har", original_name: "session.har", media_type: "application/json" })]
            : [makeArtifact(), makeArtifact({ id: "art_h", role: "har", original_name: "session.har" })],
        );
      }),
    );
    const user = userEvent.setup();
    renderInProject(<ArtifactsView initialFilters={{ role: "", status: "VALIDATED", classification: "" }} />, makeProject());
    const table = await screen.findByRole("table", { name: "Project artifacts" });
    expect(within(table).getByText("order.png")).toBeInTheDocument();
    expect(within(table).getAllByText("Screenshot").length).toBeGreaterThan(0);
    expect(queries[0]).toContain("status=VALIDATED");

    await user.selectOptions(screen.getByRole("combobox", { name: "Filter by role" }), "har");
    await waitFor(() => expect(within(screen.getByRole("table", { name: "Project artifacts" })).queryByText("order.png")).toBeNull());
    expect(queries.at(-1)).toContain("role=har");
    expect(navigation.router.replace).toHaveBeenLastCalledWith("/projects/prj_demo/artifacts?role=har&status=VALIDATED", { scroll: false });
  });

  it("NFR-25: downloads an artifact through a short-lived link rewritten to the same-origin proxy", async () => {
    server.use(
      http.get(api("projects/prj_demo/artifacts"), () => page([makeArtifact()])),
      http.post(api("artifacts/art_1/download-link"), () =>
        HttpResponse.json({ url: "/api/v1/artifacts/art_1/download?token=bcd1.tok", expires_at: "2099-01-01T00:05:00Z" }),
      ),
    );
    const clicked: string[] = [];
    const original = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement) {
      clicked.push(this.getAttribute("href") ?? "");
    };
    try {
      const user = userEvent.setup();
      renderInProject(<ArtifactsView />, makeProject());
      const table = await screen.findByRole("table", { name: "Project artifacts" });
      await user.click(within(table).getByRole("button", { name: "Download" }));
      expect(await screen.findByText(/The signed link expires at/)).toBeInTheDocument();
      expect(clicked).toEqual(["/api/proxy/artifacts/art_1/download?token=bcd1.tok"]);
    } finally {
      HTMLAnchorElement.prototype.click = original;
    }
  });
});
