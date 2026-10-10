"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, DataTable, EmptyState, EnumBadge, JsonView, LoadMore, Loading, Notice, PageHeader, Panel, ShortId, Td, TextField } from "@/components/ui";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

/** Converts a `datetime-local` value to an ISO timestamp (UTC); empty stays null. */
export function localToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function AuditExport({ projectId }: { projectId: string }) {
  const { t } = useI18n();
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.createAuditExport(projectId, { since: localToIso(since), until: localToIso(until) }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <TextField label={t("audit.since")} type="datetime-local" value={since} onChange={(e) => setSince(e.target.value)} />
        <TextField label={t("audit.until")} type="datetime-local" value={until} onChange={(e) => setUntil(e.target.value)} />
        <Button type="submit" busy={busy} disabled={busy}>
          {t("audit.export")}
        </Button>
      </div>
      {result ? (
        <Notice tone="ok" live>
          {t("audit.exportRequested")}
          <div className="mt-1">
            <JsonView value={result} />
          </div>
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function AuditLog() {
  const { t, formatDateTime } = useI18n();
  const { project } = useProject();
  const audit = usePaged(`audit:${project.id}`, (cursor, signal) => api.listAudit(project.id, { cursor, signal, limit: 50 }));
  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("audit.title")} actions={<Button variant="ghost" onClick={audit.reload}>{t("common.refresh")}</Button>} />
      {can(project.my_role, "audit:read") ? (
        <Panel headingLevel={3} title={t("audit.export")}>
          <AuditExport projectId={project.id} />
        </Panel>
      ) : null}
      {audit.error ? <ErrorView error={audit.error} onRetry={audit.reload} /> : null}
      {audit.loading && audit.items.length === 0 ? <Loading /> : null}
      {!audit.loading && !audit.error && audit.items.length === 0 ? <EmptyState>{t("audit.empty")}</EmptyState> : null}
      {audit.items.length > 0 ? (
        <DataTable
          caption={t("audit.title")}
          headers={[t("audit.col.time"), t("audit.col.principal"), t("audit.col.operation"), t("audit.col.subject"), t("audit.col.outcome"), t("audit.col.request"), t("common.details")]}
        >
          {audit.items.map((event) => (
            <tr key={event.id}>
              <Td className="whitespace-nowrap text-xs">{formatDateTime(event.occurred_at)}</Td>
              <Td>
                <ShortId value={event.principal_id} />
              </Td>
              <Td className="font-mono text-xs">{event.operation}</Td>
              <Td className="break-all text-xs">{event.subject_ref ?? "—"}</Td>
              <Td>
                <EnumBadge kind="auditOutcome" value={event.outcome} />
              </Td>
              <Td>
                <ShortId value={event.request_id} />
              </Td>
              <Td>{event.metadata && Object.keys(event.metadata).length > 0 ? <JsonView value={event.metadata} label={t("common.details")} /> : "—"}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={audit.hasMore} loading={audit.loading} onClick={audit.loadMore} />
    </div>
  );
}
