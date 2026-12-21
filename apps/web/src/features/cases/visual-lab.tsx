// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useRef, useState } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { BlockedNotice, ErrorView, FeatureUnavailable, isNotFound } from "@/components/error-view";
import { Badge, Button, CheckboxField, DataTable, EmptyState, LiveStatus, Loading, Mono, Notice, Panel, ShortId, Td } from "@/components/ui";
import { EvidenceConflicts } from "@/features/cases/evidence-conflicts";
import { EvidenceRef } from "@/features/cases/evidence-ref";
import { type Overlay } from "@/features/cases/visual-comparison";
import { ComparePanel, DifferenceView, OverlaysPanel } from "@/features/cases/visual-compare";
import { boxOverlay, FrameImage, FrameObservations, FrameStrip, frameTitle, NoObservations, OcrStatusNotice } from "@/features/cases/visual-frames";
import { DomCorrelation, GroundingPanel } from "@/features/cases/visual-grounding";
import { LegacyVisualLab } from "@/features/cases/visual-lab-legacy";
import { blockedCapabilities, framesOf, observationsOnFrame, ocrCapability, TIMELINE_POLL_MS, type NormalizedBox } from "@/features/cases/visual-model";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type AnalysisOut, type Overlay as TimelineOverlay, type OverlayOut, type VisualTimeline, type VisualTimelineOut } from "@/lib/api/types";
import { useInterval } from "@/lib/hooks/use-interval";
import { useResource } from "@/lib/hooks/use-resource";

export {
  capabilityIssues,
  domObservations,
  hostMediaIssues,
  loadAllObservations,
  observationsFor,
  observationType,
  ocrCaptions,
} from "@/features/cases/visual-lab-legacy";

const STATUS_TONE = { NOT_BUILT: "neutral", PENDING: "info", READY: "ok", FAILED: "danger" } as const;

/** Latest overlay per frame: answers of the overlays route replace the timeline's entries. */
export function mergeOverlays(base: readonly TimelineOverlay[], updates: readonly TimelineOverlay[]): TimelineOverlay[] {
  const byFrame = new Map(base.map((o) => [o.frame_id, o]));
  for (const o of updates) byFrame.set(o.frame_id, o);
  return [...byFrame.values()];
}

function CapabilitiesView({ timeline }: { timeline: VisualTimeline }) {
  const { t, tEnum } = useI18n();
  const capabilities = timeline.capabilities ?? [];
  const blocked = blockedCapabilities(capabilities);
  if (capabilities.length === 0) return null;
  return (
    <div className="space-y-2">
      {blocked.map((c) => (
        <BlockedNotice
          key={c.component}
          title={t("lab.hostToolBlocked", { tool: c.component })}
          reason={c.detail || tEnum("level", c.level)}
          remediation={c.remediation}
          tone={c.level === "unsupported" ? "neutral" : "warn"}
        />
      ))}
      <ul className="flex flex-wrap gap-2 text-xs" aria-label={t("lab.tools")}>
        {capabilities.map((c) => (
          <li key={c.component}>
            <Badge tone={c.level === "supported" ? "ok" : c.level === "experimental" ? "info" : "warn"}>
              {c.component}: {tEnum("level", c.level)}
              {c.version ? ` ${c.version}` : ""}
            </Badge>
          </li>
        ))}
      </ul>
    </div>
  );
}

function CorrectionsHistory({ timeline }: { timeline: VisualTimeline }) {
  const { t, tEnum } = useI18n();
  const corrections = timeline.corrections ?? [];
  const byId = new Map((timeline.observations ?? []).map((o) => [o.id, o]));
  if (corrections.length === 0) return <EmptyState>{t("lab.corrections.none")}</EmptyState>;
  return (
    <DataTable caption={t("lab.corrections.title")} captionHidden headers={[t("conflict.col.observation"), t("lab.correction.action"), t("lab.corrections.value"), t("conflict.author"), t("lab.correction.reason")]}>
      {corrections.map((c, index) => (
        <tr key={`${c.observation_id}:${index}`}>
          <Td className="max-w-xs">{byId.get(c.observation_id)?.text_sanitized ?? <ShortId value={c.observation_id} />}</Td>
          <Td>{tEnum("correctionAction", c.action)}</Td>
          <Td className="text-xs">{c.text ?? (c.bbox ? <Mono>{c.bbox.join(", ")}</Mono> : "—")}</Td>
          <Td>
            <Mono className="text-xs">{c.author}</Mono>
          </Td>
          <Td className="text-xs">{c.reason || "—"}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

interface Focus {
  frameId: string;
  bbox: NormalizedBox;
  label: string;
}

/** A READY timeline: frames, viewer, observations and corrections, grounding, DOM, comparison, overlays. */
function TimelineView({ caseId, timeline, canWrite, onTimeline, onReload }: { caseId: string; timeline: VisualTimeline; canWrite: boolean; onTimeline: (next: VisualTimelineOut) => void; onReload: () => void }) {
  const { t, tEnum, formatDuration } = useI18n();
  const frames = useMemo(() => framesOf(timeline), [timeline]);
  const [selectedId, setSelectedId] = useState<string | null>(frames[0]?.id ?? null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [focus, setFocus] = useState<Focus | null>(null);
  const [showRegions, setShowRegions] = useState(true);
  const [showWords, setShowWords] = useState(false);
  const [overlayUpdates, setOverlayUpdates] = useState<TimelineOverlay[]>([]);
  const [announcement, setAnnouncement] = useState("");
  const viewerRef = useRef<HTMLDivElement>(null);
  const selected = frames.find((f) => f.id === selectedId) ?? frames[0] ?? null;
  const counts = useMemo(() => {
    const map = new Map<string, number>();
    for (const o of timeline.observations ?? []) map.set(o.frame_id, (map.get(o.frame_id) ?? 0) + 1);
    return map;
  }, [timeline.observations]);
  const ocr = ocrCapability(timeline.capabilities);
  const observations = selected ? observationsOnFrame(timeline, selected.id) : [];
  const overlays: Overlay[] = [];
  if (selected && showRegions) {
    observations.forEach((o, index) => overlays.push(...boxOverlay(o.bbox, String(index + 1), o.id === activeId ? "active" : "observation")));
  }
  if (selected && showWords) {
    observations.forEach((o) => (o.word_boxes ?? []).forEach((w) => overlays.push(...boxOverlay(w.bbox, "", "word"))));
  }
  if (selected && focus && focus.frameId === selected.id) overlays.push(...boxOverlay(focus.bbox, focus.label, "active"));

  const showOnFrame = (frameId: string, bbox: NormalizedBox | null, label: string, observationId: string | null) => {
    setSelectedId(frameId);
    setActiveId(observationId);
    setFocus(bbox ? { frameId, bbox, label } : null);
    const frame = frames.find((f) => f.id === frameId);
    setAnnouncement(t("lab.showing", { label, frame: frame ? frameTitle(frame, t, tEnum, formatDuration) : frameId }));
    viewerRef.current?.focus();
  };

  return (
    <div className="space-y-4">
      <CapabilitiesView timeline={timeline} />
      {(timeline.notes ?? []).length > 0 ? (
        <Notice tone="neutral" title={t("visual.notes")}>
          <ul className="list-disc pl-5">
            {(timeline.notes ?? []).map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </Notice>
      ) : null}
      {timeline.truncated ? <Notice tone="warn">{t("lab.timelineTruncated")}</Notice> : null}
      <LiveStatus message={announcement} />

      <Panel title={t("lab.timeline")} headingLevel={3}>
        {frames.length === 0 ? (
          <EmptyState>{t("lab.noFrames")}</EmptyState>
        ) : (
          <FrameStrip
            frames={frames}
            selectedId={selected?.id ?? null}
            counts={counts}
            onSelect={(id) => {
              setSelectedId(id);
              setActiveId(null);
            }}
          />
        )}
      </Panel>

      {selected ? (
        <Panel title={t("lab.viewerTitle", { name: frameTitle(selected, t, tEnum, formatDuration) })} headingLevel={3}>
          <div ref={viewerRef} tabIndex={-1} className="space-y-3 outline-none">
            <OcrStatusNotice frame={selected} capability={ocr} />
            <div className="flex flex-wrap items-start gap-4 text-xs">
              <div>
                <span className="block font-medium">{t("lab.frameEvidence")}</span>
                <EvidenceRef artifactId={selected.evidence.artifact_id} locator={selected.evidence.locator} />
              </div>
              <div className="flex flex-col gap-1">
                <CheckboxField label={t("lab.showRegions")} checked={showRegions} onChange={(e) => setShowRegions(e.target.checked)} />
                <CheckboxField label={t("lab.showWords")} checked={showWords} onChange={(e) => setShowWords(e.target.checked)} />
              </div>
            </div>
            <FrameImage
              key={selected.id}
              frame={selected}
              overlays={overlays}
              alt={t("lab.frameAlt", { name: frameTitle(selected, t, tEnum, formatDuration), count: observations.filter((o) => o.bbox).length })}
            />
            <section className="space-y-2">
              <h4 className="text-sm font-semibold">{t("lab.observationsTitle")}</h4>
              {observations.length === 0 ? <NoObservations frame={selected} /> : null}
              <FrameObservations
                caseId={caseId}
                observations={observations}
                activeId={activeId}
                canCorrect={canWrite}
                onActivate={(id) => {
                  setActiveId(id);
                  setFocus(null);
                }}
                onCorrected={(next) => {
                  setAnnouncement(t("lab.correction.saved"));
                  onTimeline(next);
                }}
              />
            </section>
          </div>
        </Panel>
      ) : null}

      <Panel title={t("lab.ground.title")} headingLevel={3}>
        <GroundingPanel
          caseId={caseId}
          frames={frames}
          ocr={ocr}
          history={timeline.groundings ?? []}
          onRecorded={onReload}
          onShow={(frameId, bbox) => showOnFrame(frameId, bbox, "G", null)}
        />
      </Panel>

      <Panel title={t("lab.domTitle")} headingLevel={3}>
        <p className="mb-2 text-xs text-muted">{t("lab.domHelp")}</p>
        <DomCorrelation
          matches={timeline.dom_matches ?? []}
          elements={timeline.dom_elements ?? []}
          observations={timeline.observations ?? []}
          domArtifactId={timeline.dom_artifact_id}
          onShowObservation={(id) => {
            const o = (timeline.observations ?? []).find((x) => x.id === id);
            if (o) showOnFrame(o.frame_id, o.bbox ?? null, o.text_sanitized || o.id, o.id);
          }}
        />
      </Panel>

      <Panel title={t("lab.compare.title")} headingLevel={3}>
        <div className="space-y-4">
          {(timeline.differences ?? []).length > 0 ? (
            <section className="space-y-2">
              <h4 className="text-sm font-semibold">{t("lab.compare.recorded")}</h4>
              {(timeline.differences ?? []).map((d) => (
                <DifferenceView key={d.id} difference={d} frames={frames} />
              ))}
            </section>
          ) : null}
          <ComparePanel caseId={caseId} frames={frames} onOverlays={(out: OverlayOut) => setOverlayUpdates((prev) => mergeOverlays(prev, out.overlays ?? []))} />
        </div>
      </Panel>

      <Panel title={t("lab.overlays.title")} headingLevel={3}>
        <OverlaysPanel
          caseId={caseId}
          frames={frames}
          overlays={mergeOverlays(timeline.overlays ?? [], overlayUpdates)}
          onOverlays={(out) => setOverlayUpdates((prev) => mergeOverlays(prev, out.overlays ?? []))}
        />
      </Panel>

      <Panel title={t("lab.corrections.title")} headingLevel={3}>
        <CorrectionsHistory timeline={timeline} />
      </Panel>
    </div>
  );
}

function StatusHeader({ out, onRefresh }: { out: VisualTimelineOut; onRefresh: () => void }) {
  const { t, tEnum, formatDateTime } = useI18n();
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm">
      <span className="font-medium">{t("lab.status")}:</span>
      <Badge tone={STATUS_TONE[out.status]}>{tEnum("visualStatus", out.status)}</Badge>
      {out.updated_at ? <span className="text-muted">{t("lab.updated", { time: formatDateTime(out.updated_at) })}</span> : null}
      <Button variant="ghost" onClick={onRefresh}>
        {t("common.refresh")}
      </Button>
      {out.timeline_artifact_id ? (
        <ArtifactDownloadButton artifactId={out.timeline_artifact_id} fileName={`visual-timeline-${out.case_id}.json`} label={t("lab.downloadTimeline")} compact variant="ghost" />
      ) : null}
    </div>
  );
}

/**
 * FP-09 visual laboratory on `GET /cases/{id}/visual-timeline`: frames (screenshots, references,
 * video keyframes), OCR text with boxes, region grounding, DOM correlation, expected/actual/difference
 * with masks, overlays, an evidence link on every observation, manual corrections, and honest BLOCKED
 * states with the reason and remediation when a media tool is missing (FT-26). Evidence conflicts of
 * the analysis are shown first (FT-06). An API without the timeline routes gets the observation-based
 * lab instead.
 */
export function VisualLab({
  caseId,
  analysis,
  canWrite = false,
  onAnalysisChange,
}: {
  caseId: string;
  analysis?: AnalysisOut;
  canWrite?: boolean;
  onAnalysisChange?: () => void;
}) {
  const { t } = useI18n();
  const res = useResource(`visual-timeline:${caseId}`, (signal) => api.getVisualTimeline(caseId, { signal }));
  const out = res.data;
  useInterval(res.reload, out?.status === "PENDING" && !res.loading ? TIMELINE_POLL_MS : null);
  const conflicts = analysis ? <EvidenceConflicts analysis={analysis} caseId={caseId} canResolve={canWrite} onResolved={onAnalysisChange} /> : null;

  if (res.loading && !out) return <Loading />;
  if (isNotFound(res.error) && !out) {
    return (
      <div className="space-y-4">
        {conflicts}
        <FeatureUnavailable message={t("lab.timelineUnavailable")} />
        <LegacyVisualLab caseId={caseId} />
      </div>
    );
  }
  if (!out) return <ErrorView error={res.error} onRetry={res.reload} />;
  return (
    <div className="space-y-4">
      <Notice tone="info">{t("lab.timelineIntro")}</Notice>
      {conflicts}
      <StatusHeader out={out} onRefresh={res.reload} />
      {res.error ? <ErrorView error={res.error} onRetry={res.reload} /> : null}
      {out.status === "NOT_BUILT" ? (
        <Notice tone="neutral" title={t("lab.notBuilt")}>
          {out.reason || t("lab.notBuiltHelp")}
        </Notice>
      ) : null}
      {out.status === "PENDING" ? (
        <Notice tone="info" live title={t("lab.pending")}>
          {out.reason || t("lab.pendingHelp", { seconds: TIMELINE_POLL_MS / 1000 })}
        </Notice>
      ) : null}
      {out.status === "FAILED" ? (
        <Notice tone="danger" title={t("lab.failed")}>
          {out.reason || t("lab.failedHelp")}
        </Notice>
      ) : null}
      {out.status === "READY" && !out.timeline ? <Notice tone="warn">{t("lab.readyWithoutTimeline")}</Notice> : null}
      {out.timeline ? <TimelineView caseId={caseId} timeline={out.timeline} canWrite={canWrite} onTimeline={(next) => res.setData(next)} onReload={res.reload} /> : null}
    </div>
  );
}
