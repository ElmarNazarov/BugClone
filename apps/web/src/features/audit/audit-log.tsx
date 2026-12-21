// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { ErrorView } from "@/components/error-view";
import {
  Badge,
  Button,
  DataTable,
  EmptyState,
  EnumBadge,
  JsonView,
  KeyValues,
  LoadMore,
  Loading,
  Notice,
  PageHeader,
  Panel,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type AuditExportOut } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

/** Converts a `datetime-local` value to an ISO timestamp (UTC); empty stays null. */
export function localToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function AuditExport({ projectId }: { projectId: string }) {
  const { t, formatNumber } = useI18n();
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<AuditExportOut | null>(null);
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
        <div className="space-y-2">
          <Notice tone={result.status === "FAILED" ? "danger" : "ok"} live>
            {t("audit.exportRequested")}
          </Notice>
          <KeyValues
            items={[
              [t("common.status"), <Badge key="s">{t(`auditExport.status.${result.status}`)}</Badge>],
              [t("auditExport.events"), formatNumber(result.event_count ?? 0)],
              [
                t("auditExport.chain"),
                result.chain_verified ? (
                  <Badge key="c" tone="ok">
                    {t("auditExport.chainVerified")}
                  </Badge>
                ) : (
                  <Badge key="c" tone="danger">
                    {t("auditExport.chainBroken")}
                  </Badge>
                ),
              ],
              [t("auditExport.head"), <ShortId key="h" value={result.head_hash} length={16} />],
            ]}
          />
          {result.artifact_id ? (
            <ArtifactDownloadButton artifactId={result.artifact_id} fileName={`bugclone-audit-${result.id}.jsonl`} />
          ) : null}
        </div>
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
