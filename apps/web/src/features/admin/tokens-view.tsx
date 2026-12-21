// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import {
  Badge,
  Button,
  CheckboxGroup,
  CopyButton,
  DataTable,
  EmptyState,
  LoadMore,
  Loading,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  Td,
  TextField,
} from "@/components/ui";
import { SCOPES, splitList } from "@/features/settings/project-settings";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type PrincipalKind, type Role, type Scope, type TokenOut } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";

const ROLES: Role[] = ["agent", "developer", "reviewer", "operator", "owner"];

function tokenState(token: TokenOut, now = Date.now()): "revoked" | "expired" | "active" {
  if (token.revoked_at) return "revoked";
  return new Date(token.expires_at).getTime() <= now ? "expired" : "active";
}

/** One-time display of a freshly issued token (never stored, never logged). */
function NewTokenSecret({ token, onDismiss }: { token: string; onDismiss: () => void }) {
  const { t } = useI18n();
  return (
    <Notice tone="warn" title={t("tokens.created")} live>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <label className="sr-only" htmlFor="new-token-secret">
          {t("tokens.secretLabel")}
        </label>
        <input
          id="new-token-secret"
          readOnly
          value={token}
          className="min-w-0 flex-1 rounded-md border border-control bg-surface px-2 py-1 font-mono text-xs"
          onFocus={(event) => event.currentTarget.select()}
        />
        <CopyButton value={token} label={t("tokens.secretLabel")} />
        <Button variant="ghost" className="px-2 py-0.5 text-xs" onClick={onDismiss}>
          {t("common.close")}
        </Button>
      </div>
    </Notice>
  );
}

export function TokensView() {
  const { t, tEnum, formatDateTime } = useI18n();
  const tokens = usePaged("tokens", (cursor, signal) => api.listTokens({ cursor, signal }));
  const [name, setName] = useState("");
  const [kind, setKind] = useState<PrincipalKind>("service");
  const [role, setRole] = useState<Role>("agent");
  const [scopes, setScopes] = useState<Scope[]>(["case:read", "run:read"]);
  const [projects, setProjects] = useState("");
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [secret, setSecret] = useState<string | null>(null);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    setSecret(null);
    try {
      const created = await api.createToken({
        name: name.trim(),
        kind,
        role,
        scopes,
        project_ids: splitList(projects, /,/),
        expires_in_days: days,
      });
      setSecret(created.token ?? null);
      setName("");
      tokens.setItems((items) => [{ ...created, token: null }, ...items]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (token: TokenOut) => {
    setError(null);
    try {
      await api.revokeToken(token.id);
      tokens.setItems((items) => items.map((item) => (item.id === token.id ? { ...item, revoked_at: new Date().toISOString() } : item)));
    } catch (err) {
      setError(err);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader title={t("tokens.title")} subtitle={t("tokens.subtitle")} />
      {secret ? <NewTokenSecret token={secret} onDismiss={() => setSecret(null)} /> : null}
      <Panel title={t("tokens.create")}>
        <form onSubmit={create} className="space-y-3">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
            <TextField label={t("tokens.name")} required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
            <SelectField
              label={t("tokens.kind")}
              value={kind}
              onChange={(e) => setKind(e.target.value as PrincipalKind)}
              options={[
                { value: "service", label: tEnum("principalKind", "service") },
                { value: "user", label: tEnum("principalKind", "user") },
              ]}
            />
            <SelectField
              label={t("common.role")}
              value={role}
              onChange={(e) => setRole(e.target.value as Role)}
              options={ROLES.map((r) => ({ value: r, label: tEnum("role", r) }))}
            />
            <TextField label={t("tokens.expiresIn")} type="number" min={1} max={365} value={days} onChange={(e) => setDays(Number(e.target.value))} />
          </div>
          <TextField label={t("tokens.projects")} value={projects} onChange={(e) => setProjects(e.target.value)} />
          <CheckboxGroup legend={t("tokens.scopes")} options={SCOPES.map((s) => ({ value: s, label: s }))} value={scopes} onChange={setScopes} />
          <Button type="submit" variant="primary" busy={busy} disabled={busy || !name.trim()}>
            {t("tokens.create")}
          </Button>
        </form>
      </Panel>
      {error ? <ErrorView error={error} /> : null}
      {tokens.error ? <ErrorView error={tokens.error} onRetry={tokens.reload} /> : null}
      {tokens.loading && tokens.items.length === 0 ? <Loading /> : null}
      {!tokens.loading && !tokens.error && tokens.items.length === 0 ? <EmptyState>{t("tokens.empty")}</EmptyState> : null}
      {tokens.items.length > 0 ? (
        <DataTable
          caption={t("tokens.title")}
          headers={[t("common.name"), t("tokens.scopes"), t("common.status"), t("tokens.col.expires"), t("common.actions")]}
        >
          {tokens.items.map((token) => {
            const state = tokenState(token);
            return (
              <tr key={token.id}>
                <Td className="font-medium">{token.name}</Td>
                <Td className="max-w-md text-xs">{token.scopes.join(", ") || "—"}</Td>
                <Td>
                  <Badge tone={state === "active" ? "ok" : "neutral"}>{t(`tokens.${state}`)}</Badge>
                </Td>
                <Td className="whitespace-nowrap text-xs">{formatDateTime(token.expires_at)}</Td>
                <Td>
                  {state === "active" ? (
                    <Button
                      variant="ghost"
                      className="px-2 py-0.5 text-xs"
                      aria-label={t("tokens.revoke", { name: token.name })}
                      onClick={() => revoke(token)}
                    >
                      {t("tokens.revokeButton")}
                    </Button>
                  ) : null}
                </Td>
              </tr>
            );
          })}
        </DataTable>
      ) : null}
      <LoadMore hasMore={tokens.hasMore} loading={tokens.loading} onClick={tokens.loadMore} />
    </div>
  );
}
