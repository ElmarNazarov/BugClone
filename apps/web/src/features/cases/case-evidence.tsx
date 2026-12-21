// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, EmptyState, LoadMore, Loading, Notice, Panel, SelectField, TextField } from "@/components/ui";
import { ArtifactTable, ArtifactUploader, UPLOAD_ROLES } from "@/features/artifacts/artifact-upload";
import { rememberArtifactId } from "@/features/artifacts/artifacts-view";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ArtifactOut, type ArtifactRole, type CaseOut } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";

function AttachById({ caseId, onAttached }: { caseId: string; onAttached: () => void }) {
  const { t, tEnum } = useI18n();
  const [artifactId, setArtifactId] = useState("");
  const [role, setRole] = useState<ArtifactRole>("screenshot");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!artifactId.trim()) return;
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      await api.attachArtifact(caseId, { artifact_id: artifactId.trim(), role });
      setArtifactId("");
      setDone(true);
      onAttached();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-2">
      <div className="flex flex-wrap items-end gap-2">
        <TextField className="min-w-64 flex-1" label={t("case.attachId")} value={artifactId} onChange={(e) => setArtifactId(e.target.value)} />
        <SelectField
          label={t("artifacts.role")}
          value={role}
          onChange={(e) => setRole(e.target.value as ArtifactRole)}
          options={UPLOAD_ROLES.map((value) => ({ value, label: tEnum("artifactRole", value) }))}
        />
        <Button type="submit" busy={busy} disabled={busy || !artifactId.trim()}>
          {t("case.attachUploaded")}
        </Button>
      </div>
      {done ? (
        <Notice tone="ok" live>
          {t("case.attached")}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function CaseEvidence({ value, canWrite }: { value: CaseOut; canWrite: boolean }) {
  const { t } = useI18n();
  const links = usePaged(`case-artifacts:${value.id}`, (cursor, signal) => api.listCaseArtifacts(value.id, { cursor, signal }));
  const [attachError, setAttachError] = useState<unknown>(null);

  const attachUploaded = async (artifact: ArtifactOut) => {
    rememberArtifactId(value.project_id, artifact.id);
    setAttachError(null);
    try {
      await api.attachArtifact(value.id, { artifact_id: artifact.id, role: artifact.role });
      links.reload();
    } catch (err) {
      setAttachError(err);
    }
  };

  return (
    <div className="space-y-4">
      <Panel title={t("case.tab.evidence")}>
        {links.loading && links.items.length === 0 ? <Loading /> : null}
        {links.error ? <ErrorView error={links.error} onRetry={links.reload} /> : null}
        {!links.loading && !links.error && links.items.length === 0 ? <EmptyState>{t("case.noEvidence")}</EmptyState> : null}
        {links.items.length > 0 ? (
          <ArtifactTable artifacts={links.items.map((link) => ({ ...link.artifact, role: link.role }))} caption={t("case.tab.evidence")} />
        ) : null}
        <LoadMore hasMore={links.hasMore} loading={links.loading} onClick={links.loadMore} />
      </Panel>
      {canWrite ? (
        <>
          <Panel title={t("artifacts.upload")}>
            <p className="mb-3 text-sm text-muted">{t("wizard.evidenceHelp")}</p>
            <ArtifactUploader projectId={value.project_id} onUploaded={attachUploaded} />
            {attachError ? (
              <div className="mt-2">
                <ErrorView error={attachError} />
              </div>
            ) : null}
          </Panel>
          <Panel title={t("case.attach")}>
            <AttachById caseId={value.id} onAttached={links.reload} />
          </Panel>
        </>
      ) : null}
    </div>
  );
}
