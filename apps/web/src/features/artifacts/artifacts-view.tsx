"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { ErrorView, isNotFound } from "@/components/error-view";
import { Button, EmptyState, FilterBar, LoadMore, Loading, Notice, PageHeader, Panel, SelectField, TextField } from "@/components/ui";
import { ArtifactTable, ArtifactUploader } from "@/features/artifacts/artifact-upload";
import { projectHref, useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import {
  ARTIFACT_ROLES,
  ARTIFACT_STATUSES,
  DATA_CLASSIFICATIONS,
  type ArtifactOut,
  type ArtifactRole,
  type ArtifactStatus,
  type DataClassification,
} from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";
import { pickEnum, queryString } from "@/lib/query";

const STORAGE_PREFIX = "bc_recent_artifacts:";
const MAX_RECENT = 50;

/** Remembers only artifact ids (never content) for this browser session (fallback for APIs without a listing). */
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
    // storage unavailable (private mode): the fallback list simply stays empty
  }
}

export interface ArtifactFilters {
  role: ArtifactRole | "";
  status: ArtifactStatus | "";
  classification: DataClassification | "";
}

/** Reads `?role=&status=&classification=` (unknown values are ignored, never sent to the API). */
export function artifactFiltersFrom(search: Record<string, string | string[] | undefined>): ArtifactFilters {
  return {
    role: pickEnum(search.role, ARTIFACT_ROLES),
    status: pickEnum(search.status, ARTIFACT_STATUSES),
    classification: pickEnum(search.classification, DATA_CLASSIFICATIONS),
  };
}

function ArtifactActions({ artifact }: { artifact: ArtifactOut }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-1">
      <ArtifactDownloadButton artifactId={artifact.id} fileName={artifact.original_name ?? undefined} compact />
      {artifact.sanitized_artifact_id ? (
        <ArtifactDownloadButton
          artifactId={artifact.sanitized_artifact_id}
          label={t("artifacts.downloadSanitized")}
          compact
        />
      ) : null}
    </div>
  );
}

/** Fallback for APIs without `GET /projects/{id}/artifacts`: ids remembered in this browser session. */
function SessionArtifacts({ projectId, added }: { projectId: string; added: ArtifactOut[] }) {
  const { t } = useI18n();
  const [artifacts, setArtifacts] = useState<ArtifactOut[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    const ids = readRecentArtifactIds(projectId);
    Promise.allSettled(ids.map((id) => api.getArtifact(id, { signal: controller.signal }))).then((results) => {
      if (controller.signal.aborted) return;
      setArtifacts(results.flatMap((r) => (r.status === "fulfilled" ? [r.value] : [])));
    });
    return () => controller.abort();
  }, [projectId]);
  const merged = [...added, ...artifacts.filter((a) => !added.some((b) => b.id === a.id))];
  return (
    <div className="space-y-3">
      <Notice tone="neutral">{t("artifacts.listNote")}</Notice>
      {merged.length === 0 ? (
        <EmptyState>{t("artifacts.noRecent")}</EmptyState>
      ) : (
        <ArtifactTable artifacts={merged} caption={t("artifacts.recent")} action={(a) => <ArtifactActions artifact={a} />} />
      )}
    </div>
  );
}

export function ArtifactsView({ initialFilters }: { initialFilters?: ArtifactFilters }) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const router = useRouter();
  const [filters, setFilters] = useState<ArtifactFilters>(initialFilters ?? { role: "", status: "", classification: "" });
  const [added, setAdded] = useState<ArtifactOut[]>([]);
  const [lookupId, setLookupId] = useState("");
  const [lookupError, setLookupError] = useState<unknown>(null);
  const [lookupBusy, setLookupBusy] = useState(false);
  const listing = usePaged(`project-artifacts:${project.id}:${filters.role}:${filters.status}:${filters.classification}`, (cursor, signal) =>
    api.listProjectArtifacts(project.id, { cursor, signal, ...filters }),
  );
  const fallback = isNotFound(listing.error);

  const add = useCallback(
    (artifact: ArtifactOut) => {
      rememberArtifactId(project.id, artifact.id);
      setAdded((prev) => [artifact, ...prev.filter((a) => a.id !== artifact.id)]);
    },
    [project.id],
  );

  const changeFilter = (next: ArtifactFilters) => {
    setFilters(next);
    router.replace(`${projectHref(project.id, "/artifacts")}${queryString({ ...next })}`, { scroll: false });
  };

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

  const listed = [...added, ...listing.items.filter((a) => !added.some((b) => b.id === a.id))];

  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("artifacts.title")} subtitle={t("artifacts.subtitle")} />
      {can(project.my_role, "artifact:write") ? (
        <Panel headingLevel={3} title={t("artifacts.upload")}>
          <p className="mb-3 text-sm text-muted">{t("wizard.evidenceHelp")}</p>
          <ArtifactUploader projectId={project.id} onUploaded={add} />
        </Panel>
      ) : null}
      <Panel headingLevel={3} title={t("artifacts.projectList")}>
        {fallback ? (
          <SessionArtifacts projectId={project.id} added={added} />
        ) : (
          <div className="space-y-3">
            <FilterBar legend={t("artifacts.filters")}>
              <SelectField
                label={t("artifacts.filter.role")}
                value={filters.role}
                onChange={(e) => changeFilter({ ...filters, role: e.target.value as ArtifactFilters["role"] })}
                options={[{ value: "", label: t("common.all") }, ...ARTIFACT_ROLES.map((r) => ({ value: r, label: tEnum("artifactRole", r) }))]}
              />
              <SelectField
                label={t("artifacts.filter.status")}
                value={filters.status}
                onChange={(e) => changeFilter({ ...filters, status: e.target.value as ArtifactFilters["status"] })}
                options={[{ value: "", label: t("common.all") }, ...ARTIFACT_STATUSES.map((s) => ({ value: s, label: tEnum("artifactStatus", s) }))]}
              />
              <SelectField
                label={t("artifacts.filter.classification")}
                value={filters.classification}
                onChange={(e) => changeFilter({ ...filters, classification: e.target.value as ArtifactFilters["classification"] })}
                options={[
                  { value: "", label: t("common.all") },
                  ...DATA_CLASSIFICATIONS.map((c) => ({ value: c, label: tEnum("classification", c) })),
                ]}
              />
            </FilterBar>
            {listing.error ? <ErrorView error={listing.error} onRetry={listing.reload} /> : null}
            {listing.loading && listed.length === 0 ? <Loading /> : null}
            {!listing.loading && !listing.error && listed.length === 0 ? <EmptyState>{t("artifacts.emptyProject")}</EmptyState> : null}
            {listed.length > 0 ? (
              <ArtifactTable artifacts={listed} caption={t("artifacts.projectList")} action={(a) => <ArtifactActions artifact={a} />} />
            ) : null}
            <LoadMore hasMore={listing.hasMore} loading={listing.loading} onClick={listing.loadMore} />
          </div>
        )}
      </Panel>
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
    </div>
  );
}
