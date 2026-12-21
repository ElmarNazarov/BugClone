// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { PreferenceControls } from "@/components/app-shell";
import { Button, Notice, TextField } from "@/components/ui";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";

const OIDC_ERRORS = new Set([
  "oidc_denied",
  "oidc_state",
  "oidc_exchange",
  "oidc_token",
  "oidc_rejected",
  "api_unavailable",
]);

export function LoginForm({
  next,
  oidcEnabled,
  errorCode,
}: {
  next: string;
  oidcEnabled: boolean;
  errorCode: string | null;
}) {
  const { t } = useI18n();
  const router = useRouter();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(
    errorCode && OIDC_ERRORS.has(errorCode) ? t(`login.error.${errorCode}` as MessageKey) : null,
  );

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "content-type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ token: token.trim() }),
      });
      if (response.ok) {
        setToken("");
        router.replace(next);
        router.refresh();
        return;
      }
      let message = t("login.rejected");
      try {
        const body = (await response.json()) as { error?: { code?: string; message?: string } };
        if (body.error?.code === "BACKEND_UNAVAILABLE") message = t("error.backendUnavailable");
        else if (response.status !== 401 && body.error?.message) message = body.error.message;
      } catch {
        // keep the generic message
      }
      setError(message);
    } catch {
      setError(t("error.network"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main id="main" className="flex min-h-screen items-center justify-center px-4 py-10">
      <div className="w-full max-w-md">
        <div className="mb-4 flex justify-end">
          <PreferenceControls />
        </div>
        <div className="rounded-lg border border-line bg-surface p-6 shadow-sm">
          <div className="mb-5 flex items-center gap-2">
            <span aria-hidden="true" className="inline-block h-6 w-6 rounded bg-accent" />
            <div>
              <h1 className="text-lg font-semibold">{t("login.title")}</h1>
              <p className="text-xs text-muted">{t("app.tagline")}</p>
            </div>
          </div>
          {error ? (
            <div className="mb-4">
              <Notice tone="danger" live>
                {error}
              </Notice>
            </div>
          ) : null}
          <form onSubmit={submit} className="space-y-4" noValidate>
            <TextField
              label={t("login.tokenLabel")}
              help={t("login.tokenHelp")}
              type="password"
              autoComplete="off"
              spellCheck={false}
              required
              value={token}
              onChange={(event) => setToken(event.target.value)}
            />
            <Button type="submit" variant="primary" className="w-full" busy={busy} disabled={busy || !token.trim()}>
              {busy ? t("login.submitting") : t("login.submit")}
            </Button>
          </form>
          {oidcEnabled ? (
            <>
              <p className="my-4 text-center text-xs uppercase tracking-wide text-muted">{t("login.or")}</p>
              <a
                href={`/api/auth/oidc/login?next=${encodeURIComponent(next)}`}
                className="flex w-full items-center justify-center rounded-md border border-control px-3 py-1.5 text-sm font-medium text-fg no-underline hover:bg-surface-2"
              >
                {t("login.oidc")}
              </a>
            </>
          ) : null}
        </div>
      </div>
    </main>
  );
}
