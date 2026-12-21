// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useRef, useState, type DragEvent, type ReactNode } from "react";

import { ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EnumBadge, ShortId, Spinner, Td, cx } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type ArtifactOut, type ArtifactRole } from "@/lib/api/types";

export const UPLOAD_ROLES: ArtifactRole[] = [
  "screenshot",
  "reference_screenshot",
  "video",
  "report_text",
  "pdf",
  "har",
  "log",
  "otel_trace",
  "playwright_trace",
  "sentry_event",
  "jaeger_trace",
  "evidence_bundle",
  "openapi",
  "schema_dump",
  "reference_dataset",
  "fixture",
  "patch",
  "other",
];

export function guessRole(file: Pick<File, "name" | "type">): ArtifactRole {
  const name = file.name.toLowerCase();
  if (name.endsWith(".bugclone-evidence.json")) return "evidence_bundle";
  if (file.type.startsWith("image/")) return "screenshot";
  if (file.type.startsWith("video/")) return "video";
  if (name.endsWith(".har")) return "har";
  if (name.endsWith(".pdf")) return "pdf";
  if (name.endsWith(".patch") || name.endsWith(".diff")) return "patch";
  if (name.endsWith(".sql")) return "schema_dump";
  if (name.includes("openapi") || name.includes("swagger")) return "openapi";
  if (name.endsWith(".zip") && name.includes("trace")) return "playwright_trace";
  if (name.includes("otel") || name.includes("otlp")) return "otel_trace";
  if (name.includes("sentry")) return "sentry_event";
  if (name.includes("jaeger")) return "jaeger_trace";
  if (name.endsWith(".log")) return "log";
  if (name.endsWith(".txt") || name.endsWith(".md")) return "report_text";
  return "other";
}

const POLL_MS = 1500;
const POLL_ATTEMPTS = 40;

/** Polls GET /artifacts/{id} while the artifact is still QUARANTINED (validation + privacy scan). */
export function useArtifactSettled(initial: ArtifactOut): ArtifactOut {
  const [artifact, setArtifact] = useState(initial);
  useEffect(() => {
    if (artifact.status !== "QUARANTINED") return;
    const controller = new AbortController();
    let attempts = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      attempts += 1;
      try {
        const next = await api.getArtifact(artifact.id, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setArtifact(next);
        if (next.status !== "QUARANTINED") return;
      } catch {
        if (controller.signal.aborted) return;
      }
      if (attempts < POLL_ATTEMPTS) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [artifact.id, artifact.status]);
  return artifact;
}

export function ArtifactScanSummary({ artifact }: { artifact: ArtifactOut }) {
  const { t } = useI18n();
  const scan = artifact.scan;
  const findings = scan?.findings_count ?? 0;
  return (
    <div className="space-y-1 text-xs">
      <p>
        {findings > 0
          ? t("artifacts.scanFindings", { count: findings, kinds: (scan?.finding_kinds ?? []).join(", ") || "—" })
          : t("artifacts.scanClean")}
      </p>
      <p className="flex flex-wrap gap-1">
        <Badge tone={scan?.blocked_external === false ? "info" : "neutral"}>
          {scan?.blocked_external === false ? t("artifacts.allowedExternal") : t("artifacts.blockedExternal")}
        </Badge>
        {scan?.truncated ? <Badge tone="warn">{t("artifacts.truncated")}</Badge> : null}
      </p>
      {artifact.sanitized_artifact_id ? (
        <p className="text-muted">{t("artifacts.sanitizedCopy", { id: artifact.sanitized_artifact_id })}</p>
      ) : null}
      {(scan?.notes ?? []).map((note, index) => (
        <p key={index} className="text-muted">
          {note}
        </p>
      ))}
    </div>
  );
}

export function ArtifactStatus({ artifact }: { artifact: ArtifactOut }) {
  const { t } = useI18n();
  return (
    <span className="inline-flex items-center gap-1.5" title={t(`artifacts.statusHelp.${artifact.status}`)}>
      {artifact.status === "QUARANTINED" ? <Spinner /> : null}
      <EnumBadge kind="artifactStatus" value={artifact.status} />
    </span>
  );
}

export function ArtifactRow({
  artifact: initial,
  action,
  onUpdate,
}: {
  artifact: ArtifactOut;
  action?: (a: ArtifactOut) => ReactNode;
  onUpdate?: (a: ArtifactOut) => void;
}) {
  const { tEnum, formatBytes } = useI18n();
  const artifact = useArtifactSettled(initial);
  const onUpdateRef = useRef(onUpdate);
  useEffect(() => {
    onUpdateRef.current = onUpdate;
  });
  useEffect(() => {
    if (artifact !== initial) onUpdateRef.current?.(artifact);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- report only settled changes
  }, [artifact]);
  return (
    <tr>
      <Td>
        <span className="font-medium">{artifact.original_name ?? "—"}</span>
        <div className="text-xs text-muted">
          <ShortId value={artifact.id} /> · {artifact.media_type}
        </div>
      </Td>
      <Td>
        <span className="text-xs" title={artifact.role}>
          {tEnum("artifactRole", artifact.role)}
        </span>
      </Td>
      <Td>
        <ArtifactStatus artifact={artifact} />
      </Td>
      <Td className="whitespace-nowrap tabular-nums">{formatBytes(artifact.bytes)}</Td>
      <Td>
        <span className="text-xs">{tEnum("classification", artifact.classification)}</span>
      </Td>
      <Td>
        <ArtifactScanSummary artifact={artifact} />
      </Td>
      <Td>
        <ShortId value={artifact.sha256} length={12} />
      </Td>
      {action ? <Td>{action(artifact)}</Td> : null}
    </tr>
  );
}

export function ArtifactTable({
  artifacts,
  caption,
  action,
  actionHeader,
  onUpdate,
}: {
  artifacts: ArtifactOut[];
  caption: string;
  action?: (a: ArtifactOut) => ReactNode;
  actionHeader?: string;
  onUpdate?: (a: ArtifactOut) => void;
}) {
  const { t } = useI18n();
  const headers = [
    t("artifacts.col.name"),
    t("artifacts.col.role"),
    t("artifacts.col.status"),
    t("artifacts.col.size"),
    t("artifacts.col.classification"),
    t("artifacts.col.privacy"),
    t("artifacts.col.sha"),
  ];
  if (action) headers.push(actionHeader ?? t("common.actions"));
  return (
    <DataTable caption={caption} headers={headers}>
      {artifacts.map((artifact) => (
        <ArtifactRow key={artifact.id} artifact={artifact} action={action} onUpdate={onUpdate} />
      ))}
    </DataTable>
  );
}

interface PendingFile {
  key: string;
  file: File;
  role: ArtifactRole;
  state: "pending" | "uploading" | "done" | "error";
  error?: unknown;
}

/** Drag-and-drop / file-picker upload into the project quarantine (FR-03, §4.6 New Case). */
export function ArtifactUploader({
  projectId,
  onUploaded,
}: {
  projectId: string;
  onUploaded: (artifact: ArtifactOut) => void;
}) {
  const { t, tEnum } = useI18n();
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<PendingFile[]>([]);
  const [dragging, setDragging] = useState(false);
  const busy = pending.some((p) => p.state === "uploading");

  const addFiles = (files: FileList | File[]) => {
    const next = Array.from(files).map<PendingFile>((file) => ({
      key: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2)}`,
      file,
      role: guessRole(file),
      state: "pending",
    }));
    setPending((prev) => [...prev, ...next]);
  };

  const update = (key: string, patch: Partial<PendingFile>) =>
    setPending((prev) => prev.map((p) => (p.key === key ? { ...p, ...patch } : p)));

  const uploadAll = async () => {
    for (const item of pending) {
      if (item.state === "done" || item.state === "uploading") continue;
      update(item.key, { state: "uploading", error: undefined });
      try {
        const artifact = await api.uploadArtifact(projectId, item.file, item.role, {
          idempotencyKey: newIdempotencyKey(),
        });
        update(item.key, { state: "done" });
        onUploaded(artifact);
      } catch (error) {
        update(item.key, { state: "error", error });
      }
    }
    setPending((prev) => prev.filter((p) => p.state !== "done"));
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    if (event.dataTransfer.files.length > 0) addFiles(event.dataTransfer.files);
  };

  return (
    <div className="space-y-3">
      <div
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cx(
          "flex flex-col items-center justify-center gap-2 rounded-md border-2 border-dashed px-4 py-6 text-center text-sm",
          dragging ? "border-accent bg-accent-bg" : "border-control",
        )}
      >
        <p className="text-muted">{t("artifacts.dropZone")}</p>
        <label htmlFor={inputId} className="cursor-pointer">
          <span className="sr-only">{t("artifacts.files")}</span>
          <input
            ref={inputRef}
            id={inputId}
            type="file"
            multiple
            className="text-sm file:mr-2 file:rounded-md file:border file:border-control file:bg-surface file:px-2 file:py-1 file:text-sm file:text-fg"
            onChange={(event) => {
              if (event.target.files) addFiles(event.target.files);
              event.target.value = "";
            }}
          />
        </label>
      </div>
      {pending.length > 0 ? (
        <ul className="space-y-2" aria-live="polite">
          {pending.map((item) => (
            <li key={item.key} className="rounded-md border border-line p-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate text-sm font-medium" title={item.file.name}>
                  {item.file.name}
                </span>
                <label className="flex items-center gap-1 text-xs">
                  {t("artifacts.role")}
                  <select
                    value={item.role}
                    disabled={item.state === "uploading"}
                    onChange={(event) => update(item.key, { role: event.target.value as ArtifactRole })}
                    className="rounded-md border border-control bg-surface px-1.5 py-1 text-xs"
                  >
                    {UPLOAD_ROLES.map((role) => (
                      <option key={role} value={role}>
                        {tEnum("artifactRole", role)}
                      </option>
                    ))}
                  </select>
                </label>
                {item.state === "uploading" ? (
                  <span className="flex items-center gap-1 text-xs text-muted">
                    <Spinner />
                    {t("artifacts.uploading", { name: item.file.name })}
                  </span>
                ) : (
                  <Button
                    variant="ghost"
                    className="px-2 py-0.5 text-xs"
                    aria-label={t("artifacts.remove", { name: item.file.name })}
                    onClick={() => setPending((prev) => prev.filter((p) => p.key !== item.key))}
                  >
                    {t("common.remove")}
                  </Button>
                )}
              </div>
              {item.state === "error" ? (
                <div className="mt-2">
                  <ErrorView error={item.error} />
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {pending.length > 0 ? (
        <Button variant="primary" onClick={uploadAll} busy={busy} disabled={busy}>
          {t("artifacts.uploadButton")}
        </Button>
      ) : null}
    </div>
  );
}
