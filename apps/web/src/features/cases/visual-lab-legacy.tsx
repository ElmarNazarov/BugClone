// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { BlockedNotice, ErrorView } from "@/components/error-view";
import { Badge, Button, CheckboxField, DataTable, EmptyState, EnumBadge, LiveStatus, Loading, Notice, Panel, ShortId, Td, cx } from "@/components/ui";
import { describeLocator } from "@/features/cases/locator";
import { OverlayLayer, VisualComparison, regionBox, type Overlay } from "@/features/cases/visual-comparison";
import { useI18n } from "@/i18n/provider";
import { artifactLink } from "@/lib/api/download";
import { api } from "@/lib/api/endpoints";
import { type ArtifactOut, type CapabilityReport, type Observation } from "@/lib/api/types";
import { usePaged, useResource } from "@/lib/hooks/use-resource";

const VISUAL_ROLES = new Set(["screenshot", "reference_screenshot", "video"]);
/** Observations are read page by page (API max 100 per page) up to this many pages. */
const MAX_OBSERVATION_PAGES = 20;

export async function loadAllObservations(caseId: string, signal: AbortSignal): Promise<{ items: Observation[]; truncated: boolean }> {
  const items: Observation[] = [];
  let cursor: string | null = null;
  for (let pageNo = 0; pageNo < MAX_OBSERVATION_PAGES; pageNo += 1) {
    const page = await api.listObservations(caseId, { cursor, signal, limit: 100 });
    items.push(...page.items);
    cursor = page.next_cursor ?? null;
    if (!cursor) return { items, truncated: false };
  }
  return { items, truncated: true };
}
const IMAGE_ROLES = new Set(["screenshot", "reference_screenshot"]);

export interface MediaCapabilityIssue {
  capability: "tesseract" | "ffmpeg" | "pdf_text" | string;
  status: string;
  reason: string;
  remediation: string | null;
  artifactId: string | null;
}

function dataOf(o: Observation): Record<string, unknown> {
  return o.data ?? {};
}

export function observationType(o: Observation): string | null {
  const type = dataOf(o).type;
  return typeof type === "string" ? type : null;
}

/** MISSING capability observations of the media worker (OCR/keyframes not available) — never hidden. */
export function capabilityIssues(observations: readonly Observation[]): MediaCapabilityIssue[] {
  return observations
    .filter((o) => o.fact_kind === "MISSING" && observationType(o) === "capability")
    .map((o) => {
      const data = dataOf(o);
      return {
        capability: typeof data.capability === "string" ? data.capability : "unknown",
        status: typeof data.status === "string" ? data.status : "BLOCKED",
        reason: o.text_sanitized,
        remediation: typeof data.remediation === "string" ? data.remediation : null,
        artifactId: o.locator?.artifact_id ?? o.source_artifact_id ?? null,
      };
    });
}

/** Host-level media tool reports from `/capabilities` (`media-tools:tesseract`, `…:ffmpeg`, `…:ffprobe`). */
export function hostMediaIssues(components: readonly CapabilityReport[]): CapabilityReport[] {
  return components.filter((c) => /tesseract|ffmpeg|ffprobe/i.test(c.component) && (c.level === "blocked" || c.level === "unsupported"));
}

/** Observations whose locator points into the artifact (OCR lines, keyframes, metadata). */
export function observationsFor(observations: readonly Observation[], artifactId: string): Observation[] {
  return observations.filter((o) => (o.locator?.artifact_id ?? o.source_artifact_id) === artifactId);
}

/** DOM-related observations (failed actions with selectors, DOM snapshots) for correlation with the UI. */
export function domObservations(observations: readonly Observation[]): Observation[] {
  return observations.filter((o) => {
    const data = dataOf(o);
    const params = data.params && typeof data.params === "object" ? (data.params as Record<string, unknown>) : null;
    return typeof data.selector === "string" || typeof params?.selector === "string" || observationType(o) === "dom_snapshot" || o.locator?.kind === "jsonpath";
  });
}

function vttTime(ms: number): string {
  const total = Math.max(0, Math.round(ms));
  const h = Math.floor(total / 3_600_000);
  const m = Math.floor((total % 3_600_000) / 60_000);
  const s = Math.floor((total % 60_000) / 1000);
  const rest = total % 1000;
  const pad = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${pad(h)}:${pad(m)}:${pad(s)}.${pad(rest, 3)}`;
}

/**
 * OCR text as WebVTT cue text: whitespace collapsed, the cue-timing arrow replaced, and the cue-text
 * markup characters escaped so recognised text can never open a cue tag (WebVTT §4.2.2).
 */
function vttCueText(text: string): string {
  return text
    .split("-->")
    .join("→")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** WebVTT captions from OCR text found on video keyframes (each cue lasts until the next frame). */
export function ocrCaptions(observations: readonly Observation[], durationMs: number | null): string | null {
  const cues = observations
    .filter((o) => observationType(o) === "ocr_text" && typeof o.locator?.start_ms === "number")
    .sort((a, b) => (a.locator!.start_ms ?? 0) - (b.locator!.start_ms ?? 0));
  if (cues.length === 0) return null;
  const starts = [...new Set(cues.map((c) => c.locator!.start_ms!))].sort((a, b) => a - b);
  const lines = ["WEBVTT", ""];
  starts.forEach((start, index) => {
    const end = starts[index + 1] ?? (durationMs && durationMs > start ? durationMs : start + 2000);
    const text = cues
      .filter((c) => c.locator!.start_ms === start)
      .map((c) => vttCueText(c.text_sanitized))
      .filter(Boolean)
      .join("\n");
    if (!text) return;
    lines.push(`${vttTime(start)} --> ${vttTime(end)}`, text, "");
  });
  return lines.join("\n");
}

function observationOverlays(observations: readonly Observation[], activeId: string | null): Overlay[] {
  return observations.flatMap((o, index) => {
    const bbox = o.locator?.bbox;
    if (!bbox) return [];
    const box = regionBox({ bbox }, null);
    return box ? [{ box, label: String(index + 1), tone: o.id === activeId ? ("active" as const) : ("observation" as const) }] : [];
  });
}

/** "Evidence" link of an observation: selects its artifact and region in the lab, or downloads it. */
function EvidenceLink({ observation, onShow, visual }: { observation: Observation; onShow: (o: Observation) => void; visual: boolean }) {
  const { t } = useI18n();
  const artifactId = observation.locator?.artifact_id ?? observation.source_artifact_id ?? null;
  if (!artifactId) return <span className="text-xs text-warn-fg">{t("analysis.unconfirmedNoLocator")}</span>;
  return (
    <div className="space-y-1 text-xs">
      <span className="block">
        <ShortId value={artifactId} />
        {observation.locator ? <> · {describeLocator(observation.locator, t)}</> : null}
      </span>
      {visual ? (
        <Button className="px-2 py-0.5 text-xs" onClick={() => onShow(observation)} aria-label={t("lab.showEvidenceFor", { id: observation.id })}>
          {t("lab.showEvidence")}
        </Button>
      ) : (
        <ArtifactDownloadButton artifactId={artifactId} label={t("lab.downloadEvidence")} compact />
      )}
    </div>
  );
}

function ObservationsTable({
  observations,
  caption,
  activeId,
  onActivate,
  onShow,
  visualIds,
}: {
  observations: Observation[];
  caption: string;
  activeId: string | null;
  onActivate: (id: string | null) => void;
  onShow: (o: Observation) => void;
  visualIds: ReadonlySet<string>;
}) {
  const { t, formatNumber } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={["#", t("analysis.col.fact"), t("analysis.col.kind"), t("analysis.col.confidence"), t("lab.ocrConfidence"), t("lab.evidence")]}
    >
      {observations.map((o, index) => {
        const ocr = dataOf(o).ocr_confidence;
        const artifactId = o.locator?.artifact_id ?? o.source_artifact_id ?? "";
        return (
          <tr
            key={o.id}
            className={cx(o.id === activeId && "bg-accent-bg")}
            onMouseEnter={() => onActivate(o.id)}
            onMouseLeave={() => onActivate(null)}
            onFocus={() => onActivate(o.id)}
          >
            <Td className="tabular-nums">{o.locator?.bbox ? index + 1 : "—"}</Td>
            <Td className="max-w-md">{o.text_sanitized}</Td>
            <Td>
              <EnumBadge kind="factKind" value={o.fact_kind} />
            </Td>
            <Td>
              <EnumBadge kind="confidence" value={o.confidence_class ?? "UNCERTAIN"} />
            </Td>
            <Td className="tabular-nums text-xs">{typeof ocr === "number" ? formatNumber(ocr > 1 ? ocr / 100 : ocr, { style: "percent", maximumFractionDigits: 0 }) : "—"}</Td>
            <Td>
              <EvidenceLink observation={o} onShow={onShow} visual={visualIds.has(artifactId)} />
            </Td>
          </tr>
        );
      })}
    </DataTable>
  );
}

function MediaViewer({
  artifact,
  observations,
  activeId,
  showRegions,
}: {
  artifact: ArtifactOut;
  observations: Observation[];
  activeId: string | null;
  showRegions: boolean;
}) {
  const { t, formatDuration } = useI18n();
  const link = useResource(`lab-media:${artifact.id}`, () => artifactLink(artifact.id));
  const videoRef = useRef<HTMLVideoElement>(null);
  const [seekMessage, setSeekMessage] = useState("");
  const isVideo = artifact.role === "video" || artifact.media_type.startsWith("video/");
  const meta = observations.find((o) => observationType(o) === "video_metadata" || observationType(o) === "image_metadata");
  const durationS = meta ? dataOf(meta).duration_s : null;
  const captions = useMemo(
    () => (isVideo ? ocrCaptions(observations, typeof durationS === "number" ? durationS * 1000 : null) : null),
    [isVideo, observations, durationS],
  );
  // A same-document blob: URL (CSP media-src allows blob:); revoked when the captions change or on unmount.
  const trackUrl = useMemo(
    () => (captions && typeof URL.createObjectURL === "function" ? URL.createObjectURL(new Blob([captions], { type: "text/vtt" })) : null),
    [captions],
  );
  useEffect(
    () => () => {
      if (trackUrl) URL.revokeObjectURL(trackUrl);
    },
    [trackUrl],
  );
  const keyframes = observations
    .filter((o) => observationType(o) === "keyframe")
    .sort((a, b) => (a.locator?.frame_index ?? 0) - (b.locator?.frame_index ?? 0));
  const regionObservations = observations.filter((o) => o.locator?.bbox);
  const frameOverlays = observationOverlays(regionObservations, activeId);
  const name = artifact.original_name ?? artifact.id;

  if (link.loading && !link.data) return <Loading />;
  if (link.error || !link.data) return <ErrorView error={link.error} onRetry={link.reload} />;

  const seek = (ms: number | null | undefined, label: string) => {
    if (typeof ms !== "number" || !videoRef.current) return;
    videoRef.current.currentTime = ms / 1000;
    setSeekMessage(t("lab.seeked", { label }));
  };

  return (
    <div className="space-y-3">
      {isVideo ? (
        <>
          {/* eslint-disable-next-line jsx-a11y/media-has-caption -- captions are attached when OCR text exists; otherwise there is no text to caption */}
          <video ref={videoRef} controls preload="metadata" src={link.data.href} className="block max-h-[28rem] w-full rounded-md border border-line bg-surface-2" aria-label={t("lab.videoLabel", { name })}>
            {trackUrl ? <track kind="captions" src={trackUrl} srcLang="und" label={t("lab.ocrTrack")} default /> : null}
          </video>
          <LiveStatus message={seekMessage} />
          {keyframes.length > 0 ? (
            <nav aria-label={t("lab.keyframes")}>
              <h4 className="mb-1 text-sm font-semibold">{t("lab.keyframes")}</h4>
              <ol className="flex flex-wrap gap-2">
                {keyframes.map((frame) => {
                  const ms = frame.locator?.start_ms ?? (typeof dataOf(frame).time_ms === "number" ? (dataOf(frame).time_ms as number) : null);
                  const label = t("lab.keyframeAt", { index: frame.locator?.frame_index ?? "?", time: formatDuration(ms) });
                  return (
                    <li key={frame.id}>
                      <Button className="px-2 py-0.5 text-xs" onClick={() => seek(ms, label)} disabled={ms === null}>
                        {label}
                      </Button>
                    </li>
                  );
                })}
              </ol>
            </nav>
          ) : null}
          {captions ? <p className="text-xs text-muted">{t("lab.captionsNote")}</p> : null}
        </>
      ) : (
        <figure className="space-y-1">
          <div className="relative inline-block max-w-full overflow-hidden rounded-md border border-line bg-surface-2">
            {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download */}
            <img src={link.data.href} alt={t("lab.imageAlt", { name, count: regionObservations.length })} className="block h-auto max-w-full" />
            {showRegions ? <OverlayLayer overlays={frameOverlays} /> : null}
          </div>
          <figcaption className="text-xs text-muted">{t("lab.overlayCaption", { count: frameOverlays.length })}</figcaption>
        </figure>
      )}
    </div>
  );
}

/**
 * Observation-based visual laboratory for an API without the visual-timeline routes (before contracts
 * 0.11): the case's screenshots/videos, regions from `Locator.bbox`, OCR text and DOM correlation,
 * expected/actual/difference with manual masks (`GET /cases/{id}/visual-comparison`), an evidence link
 * on every observation, and honest BLOCKED states when OCR/keyframes are missing.
 */
export function LegacyVisualLab({ caseId }: { caseId: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const artifacts = usePaged(`case-artifacts:${caseId}`, (cursor, signal) => api.listCaseArtifacts(caseId, { cursor, signal, limit: 100 }));
  const observations = useResource(`observations:${caseId}`, (signal) => loadAllObservations(caseId, signal));
  const caps = useResource("capabilities", (signal) => api.capabilities({ signal }));
  const timeline = useMemo(
    () =>
      artifacts.items
        .filter((a) => VISUAL_ROLES.has(a.role) || a.artifact.media_type.startsWith("image/") || a.artifact.media_type.startsWith("video/"))
        .map((a) => ({ ...a.artifact, role: a.role }))
        .sort((a, b) => a.created_at.localeCompare(b.created_at)),
    [artifacts.items],
  );
  const visualIds = useMemo(() => new Set(timeline.map((a) => a.id)), [timeline]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [showRegions, setShowRegions] = useState(true);
  const viewerRef = useRef<HTMLDivElement>(null);
  const selected = timeline.find((a) => a.id === selectedId) ?? null;
  const all = observations.data?.items ?? [];
  const selectedObservations = selected ? observationsFor(all, selected.id) : [];
  const issues = capabilityIssues(all);
  const hostIssues = hostMediaIssues(caps.data?.components ?? []);
  const dom = domObservations(all);

  const show = (o: Observation) => {
    const id = o.locator?.artifact_id ?? o.source_artifact_id ?? null;
    if (!id) return;
    setSelectedId(id);
    setActiveId(o.id);
    viewerRef.current?.focus();
  };

  return (
    <div className="space-y-4">
      <Notice tone="info">{t("lab.intro")}</Notice>
      {observations.data?.truncated ? <Notice tone="warn">{t("lab.observationsTruncated", { count: all.length })}</Notice> : null}
      {hostIssues.map((c) => (
        <BlockedNotice key={c.component} title={t("lab.hostToolBlocked", { tool: c.component })} reason={c.detail || tEnum("level", c.level)} remediation={c.remediation} />
      ))}

      <Panel title={t("lab.timeline")} headingLevel={3} actions={<Button variant="ghost" onClick={() => { artifacts.reload(); observations.reload(); }}>{t("common.refresh")}</Button>}>
        {artifacts.error ? <ErrorView error={artifacts.error} onRetry={artifacts.reload} /> : null}
        {artifacts.loading && artifacts.items.length === 0 ? <Loading /> : null}
        {!artifacts.loading && !artifacts.error && timeline.length === 0 ? <EmptyState>{t("lab.noMedia")}</EmptyState> : null}
        {timeline.length > 0 ? (
          <ol className="flex gap-2 overflow-x-auto pb-1" aria-label={t("lab.timeline")}>
            {timeline.map((artifact, index) => {
              const count = observationsFor(all, artifact.id).length;
              const blocked = issues.some((i) => i.artifactId === artifact.id);
              return (
                <li key={artifact.id} className="shrink-0">
                  <button
                    type="button"
                    aria-pressed={artifact.id === selectedId}
                    onClick={() => {
                      setSelectedId(artifact.id);
                      setActiveId(null);
                    }}
                    className={cx(
                      "block w-48 rounded-md border p-2 text-left text-xs",
                      artifact.id === selectedId ? "border-accent bg-accent-bg" : "border-line bg-surface hover:bg-surface-2",
                    )}
                  >
                    <span className="block font-medium">
                      {index + 1}. {tEnum("artifactRole", artifact.role)}
                    </span>
                    <span className="block truncate" title={artifact.original_name ?? artifact.id}>
                      {artifact.original_name ?? artifact.id}
                    </span>
                    <span className="block text-muted">{formatDateTime(artifact.created_at)}</span>
                    <span className="mt-1 flex flex-wrap gap-1">
                      <Badge tone="neutral">{t("lab.observationCount", { count })}</Badge>
                      {blocked ? <Badge tone="warn">{t("blocked.title")}</Badge> : null}
                    </span>
                  </button>
                </li>
              );
            })}
          </ol>
        ) : null}
      </Panel>

      {selected ? (
        <Panel title={t("lab.viewerTitle", { name: selected.original_name ?? selected.id })} headingLevel={3}>
          <div ref={viewerRef} tabIndex={-1} className="space-y-3 outline-none">
            {issues
              .filter((i) => i.artifactId === selected.id)
              .map((issue, index) => (
                <BlockedNotice
                  key={index}
                  title={issue.capability === "tesseract" ? t("lab.ocrBlocked") : issue.capability === "ffmpeg" ? t("lab.keyframesBlocked") : t("blocked.title")}
                  reason={issue.reason}
                  remediation={issue.remediation}
                  tone={issue.status === "UNSUPPORTED" ? "neutral" : "warn"}
                />
              ))}
            {!IMAGE_ROLES.has(selected.role) && selected.role !== "video" && !selected.media_type.startsWith("image/") && !selected.media_type.startsWith("video/") ? null : (
              <CheckboxField label={t("lab.showRegions")} checked={showRegions} onChange={(e) => setShowRegions(e.target.checked)} />
            )}
            <MediaViewer key={selected.id} artifact={selected} observations={selectedObservations} activeId={activeId} showRegions={showRegions} />
            <section className="space-y-2">
              <h4 className="text-sm font-semibold">{t("lab.observationsTitle")}</h4>
              {observations.error ? <ErrorView error={observations.error} onRetry={observations.reload} /> : null}
              {selectedObservations.length === 0 && !observations.loading ? (
                <EmptyState>{issues.some((i) => i.artifactId === selected.id) ? t("lab.noObservationsBlocked") : t("lab.noObservations")}</EmptyState>
              ) : null}
              {selectedObservations.length > 0 ? (
                <ObservationsTable
                  observations={selectedObservations}
                  caption={t("lab.observationsTitle")}
                  activeId={activeId}
                  onActivate={setActiveId}
                  onShow={show}
                  visualIds={visualIds}
                />
              ) : null}
            </section>
          </div>
        </Panel>
      ) : timeline.length > 0 ? (
        <p className="text-sm text-muted">{t("lab.selectHint")}</p>
      ) : null}

      <Panel title={t("lab.domTitle")} headingLevel={3}>
        <p className="mb-2 text-xs text-muted">{t("lab.domHelp")}</p>
        {dom.length === 0 ? (
          <EmptyState>{t("lab.noDom")}</EmptyState>
        ) : (
          <ObservationsTable observations={dom} caption={t("lab.domTitle")} activeId={activeId} onActivate={setActiveId} onShow={show} visualIds={visualIds} />
        )}
      </Panel>

      <VisualComparison caseId={caseId} images={timeline.filter((a) => IMAGE_ROLES.has(a.role) || a.media_type.startsWith("image/"))} />
    </div>
  );
}
