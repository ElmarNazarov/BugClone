"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Button, EmptyState, Notice, PageHeader, Panel, TextField } from "@/components/ui";
import { ArtifactTable, ArtifactUploader } from "@/features/artifacts/artifact-upload";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ArtifactOut } from "@/lib/api/types";
import { can } from "@/lib/permissions";

const STORAGE_PREFIX = "bc_recent_artifacts:";
const MAX_RECENT = 50;

/** Remembers only artifact ids (never content) for this browser session. */
export function readRecentArtifactIds(projectId: string): string[] {
  try {
    const raw = window.sessionStorage.getItem(`${STORAGE_PREFIX}${projectId}`);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

export function rememberArtifactId(projectId: string, id: string): void {
  try {
    const ids = [id, ...readRecentArtifactIds(projectId).filter((x) => x !== id)].slice(0, MAX_RECENT);
    window.sessionStorage.setItem(`${STORAGE_PREFIX}${projectId}`, JSON.stringify(ids));
  } catch {
    // storage unavailable (private mode): the list simply stays empty
  }
}

export function ArtifactsView() {
  const { t } = useI18n();
  const { project } = useProject();
  const [artifacts, setArtifacts] = useState<ArtifactOut[]>([]);
  const [lookupId, setLookupId] = useState("");
  const [lookupError, setLookupError] = useState<unknown>(null);
  const [lookupBusy, setLookupBusy] = useState(false);

  const add = useCallback(
    (artifact: ArtifactOut) => {
      rememberArtifactId(project.id, artifact.id);
      setArtifacts((prev) => [artifact, ...prev.filter((a) => a.id !== artifact.id)]);
    },
    [project.id],
  );

  useEffect(() => {
    const controller = new AbortController();
    const ids = readRecentArtifactIds(project.id);
    Promise.allSettled(ids.map((id) => api.getArtifact(id, { signal: controller.signal }))).then((results) => {
      if (controller.signal.aborted) return;
      setArtifacts(results.flatMap((r) => (r.status === "fulfilled" ? [r.value] : [])));
    });
    return () => controller.abort();
  }, [project.id]);

  const lookup = async (event: FormEvent) => {
    event.preventDefault();
    if (!lookupId.trim()) return;
    setLookupBusy(true);
    setLookupError(null);
    try {
      add(await api.getArtifact(lookupId.trim()));
      setLookupId("");
    } catch (error) {
      setLookupError(error);
    } finally {
      setLookupBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("artifacts.title")} />
      {can(project.my_role, "artifact:write") ? (
        <Panel headingLevel={3} title={t("artifacts.upload")}>
          <p className="mb-3 text-sm text-muted">{t("wizard.evidenceHelp")}</p>
          <ArtifactUploader projectId={project.id} onUploaded={add} />
        </Panel>
      ) : null}
      <Panel headingLevel={3} title={t("artifacts.lookup")}>
        <form onSubmit={lookup} className="flex flex-wrap items-end gap-2">
          <TextField
            className="min-w-64 flex-1"
            label={t("case.attachId")}
            value={lookupId}
            onChange={(event) => setLookupId(event.target.value)}
          />
          <Button type="submit" busy={lookupBusy} disabled={lookupBusy || !lookupId.trim()}>
            {t("artifacts.lookupButton")}
          </Button>
        </form>
        {lookupError ? (
          <div className="mt-2">
            <ErrorView error={lookupError} />
          </div>
        ) : null}
      </Panel>
      <Panel headingLevel={3} title={t("artifacts.recent")}>
        <div className="mb-3">
          <Notice tone="neutral">{t("artifacts.listNote")}</Notice>
        </div>
        {artifacts.length === 0 ? (
          <EmptyState>{t("artifacts.noRecent")}</EmptyState>
        ) : (
          <ArtifactTable artifacts={artifacts} caption={t("artifacts.recent")} />
        )}
      </Panel>
    </div>
  );
}
