// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { AppShell, isActivePath } from "@/components/app-shell";
import { LoginForm } from "@/features/auth/login-form";
import { ProjectsList } from "@/features/projects/projects-list";
import { UNAUTHENTICATED_EVENT } from "@/lib/api/client";
import { makeProject } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

describe("app shell (NFR-27, NFR-28)", () => {
  it("NFR-27: has a skip link, labelled navigation and marks the current page", async () => {
    navigation.pathname = "/projects/prj_demo";
    server.use(http.get(api("me"), () => HttpResponse.json({ id: "usr_1", kind: "user", display_name: "Ada", subject: "ada" })));
    renderUi(
      <AppShell>
        <p>content</p>
      </AppShell>,
    );
    expect(screen.getByRole("link", { name: "Skip to main content" })).toHaveAttribute("href", "#main");
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    expect(within(nav).getByRole("link", { name: "Projects" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "API tokens" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
    expect(await screen.findByText("Signed in as Ada")).toBeInTheDocument();
    expect(isActivePath("/projects-old", "/projects")).toBe(false);
  });

  it("NFR-28: switching to Russian re-renders every label and persists the choice", async () => {
    server.use(http.get(api("me"), () => HttpResponse.json({ id: "usr_1", kind: "user", display_name: "Ada", subject: "ada" })));
    server.use(http.get(api("projects"), () => page([makeProject()])));
    const user = userEvent.setup();
    renderUi(
      <AppShell>
        <ProjectsList />
      </AppShell>,
    );
    expect(await screen.findByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Language"), "ru");
    expect(await screen.findByRole("heading", { level: 1, name: "Проекты" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Основная навигация" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Выйти" })).toBeInTheDocument();
    expect(document.documentElement.lang).toBe("ru");
    expect(document.cookie).toContain("bc_locale=ru");
  });

  it("NFR-27: theme switch applies light/dark explicitly and remembers it", async () => {
    server.use(http.get(api("me"), () => HttpResponse.json({ id: "usr_1", kind: "user", display_name: "Ada", subject: "ada" })));
    const user = userEvent.setup();
    renderUi(<AppShell>x</AppShell>);
    await user.selectOptions(screen.getByLabelText("Theme"), "dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.cookie).toContain("bc_theme=dark");
    await user.selectOptions(screen.getByLabelText("Theme"), "system");
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });

  it("NFR-25: an expired session sends the user to the login page with a return path", async () => {
    navigation.pathname = "/cases/c1";
    server.use(http.get(api("me"), () => envelope(401, "UNAUTHENTICATED", "expired")));
    renderUi(<AppShell>x</AppShell>);
    await waitFor(() => expect(navigation.router.replace).toHaveBeenCalledWith("/login?next=%2Fcases%2Fc1"));
    window.dispatchEvent(new Event(UNAUTHENTICATED_EVENT));
    expect(navigation.router.replace).toHaveBeenCalledWith("/login?next=%2Fcases%2Fc1");
  });
});

describe("login (FR-47, NFR-25)", () => {
  it("FR-47: posts the pasted token to the same-origin auth route and continues to the next page", async () => {
    let body: unknown = null;
    server.use(
      http.post("*/api/auth/login", async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ principal: { id: "usr_1" } });
      }),
    );
    const user = userEvent.setup();
    renderUi(<LoginForm next="/cases/c1" oidcEnabled={false} errorCode={null} />);
    const field = screen.getByLabelText(/API token/);
    expect(field).toHaveAttribute("type", "password");
    expect(field).toHaveAttribute("autocomplete", "off");
    await user.type(field, "  bc_token  ");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(navigation.router.replace).toHaveBeenCalledWith("/cases/c1"));
    expect(body).toEqual({ token: "bc_token" });
    expect(field).toHaveValue("");
    expect(screen.queryByRole("link", { name: "Sign in with single sign-on" })).not.toBeInTheDocument();
  });

  it("NFR-25: shows rejections and unavailable API without echoing the token", async () => {
    let status = 401;
    server.use(
      http.post("*/api/auth/login", () =>
        status === 401 ? envelope(401, "UNAUTHENTICATED", "The API rejected this token.") : envelope(503, "BACKEND_UNAVAILABLE", "down"),
      ),
    );
    const user = userEvent.setup();
    renderUi(<LoginForm next="/projects" oidcEnabled errorCode={null} />);
    await user.type(screen.getByLabelText(/API token/), "bc_wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The API rejected this token.");
    expect(alert).not.toHaveTextContent("bc_wrong");
    status = 503;
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/unavailable|not reachable|could not be reached/i));
  });

  it("FR-47: offers single sign-on and explains OIDC callback errors", () => {
    renderUi(<LoginForm next="/cases/c1" oidcEnabled errorCode="oidc_state" />);
    expect(screen.getByRole("link", { name: "Sign in with single sign-on" })).toHaveAttribute(
      "href",
      "/api/auth/oidc/login?next=%2Fcases%2Fc1",
    );
    expect(screen.getByRole("alert")).toHaveTextContent("The sign-in session expired or was tampered with. Try again.");
  });
});
