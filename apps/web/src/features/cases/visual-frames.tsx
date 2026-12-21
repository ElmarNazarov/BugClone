// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { BlockedNotice, ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, EnumBadge, Loading, Notice, SelectField, TextField, Td, cx } from "@/components/ui";
import { EvidenceRef } from "@/features/cases/evidence-ref";
import { OverlayLayer, fromEdges, type Overlay } from "@/features/cases/visual-comparison";
import {
  buildCorrection,
  CORRECTION_ACTIONS,
  MAX_CORRECTION_REASON,
  MAX_CORRECTION_TEXT,
  type CorrectionAction,
  type CorrectionProblem,
} from "@/features/cases/visual-model";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { artifactLink } from "@/lib/api/download";
import { api } from "@/lib/api/endpoints";
import { type CapabilityReport, type TimelineFrame, type VisualObservation, type VisualTimelineOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

/** A box overlay; boxes that are not normalized are skipped (and stay listed in the tables). */
export function boxOverlay(bbox: readonly number[] | null | undefined, label: string, tone: Overlay["tone"]): Overlay[] {
  if (!bbox || bbox.length !== 4) return [];
  const box = fromEdges(bbox);
  return box ? [{ box, label, tone }] : [];
}

export function frameTitle(frame: TimelineFrame, t: ReturnType<typeof useI18n>["t"], tEnum: ReturnType<typeof useI18n>["tEnum"], formatDuration: ReturnType<typeof useI18n>["formatDuration"]): string {
  const kind = tEnum("frameKind", frame.kind);
  const at = typeof frame.time_ms === "number" ? t("lab.frameAt", { time: formatDuration(frame.time_ms) }) : "";
  return [frame.label || kind, at].filter(Boolean).join(" · ");
}

/** Timeline of frames (reference images, screenshots, video keyframes) in time order. */
export function FrameStrip({
  frames,
  selectedId,
  counts,
  onSelect,
}: {
  frames: TimelineFrame[];
  selectedId: string | null;
  counts: ReadonlyMap<string, number>;
  onSelect: (frameId: string) => void;
}) {
  const { t, tEnum, formatDuration } = useI18n();
  return (
    <ol className="flex gap-2 overflow-x-auto pb-1" aria-label={t("lab.timeline")}>
      {frames.map((frame, index) => {
        const ocr = frame.ocr_status ?? null;
        return (
          <li key={frame.id} className="shrink-0">
            <button
              type="button"
              aria-pressed={frame.id === selectedId}
              onClick={() => onSelect(frame.id)}
              className={cx(
                "block w-48 rounded-md border p-2 text-left text-xs",
                frame.id === selectedId ? "border-accent bg-accent-bg" : "border-line bg-surface hover:bg-surface-2",
              )}
            >
              <span className="block font-medium">
                {index + 1}. {tEnum("frameKind", frame.kind)}
              </span>
              <span className="block truncate">{frameTitle(frame, t, tEnum, formatDuration)}</span>
              <span className="block text-muted tabular-nums">
                {frame.width} × {frame.height}
              </span>
              <span className="mt-1 flex flex-wrap gap-1">
                <Badge tone="neutral">{t("lab.observationCount", { count: counts.get(frame.id) ?? 0 })}</Badge>
                {ocr && ocr !== "OK" ? <Badge tone={ocr === "SKIPPED" ? "neutral" : "warn"}>{tEnum("ocrStatus", ocr)}</Badge> : null}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/** The stored PNG of a frame (`image_artifact_id`) with numbered overlays; text alternative lists the count. */
export function FrameImage({ frame, overlays, alt }: { frame: TimelineFrame; overlays: Overlay[]; alt: string }) {
  const { t } = useI18n();
  const imageId = frame.image_artifact_id ?? null;
  const link = useResource(imageId ? `frame-image:${imageId}` : null, () => artifactLink(imageId as string));
  if (!imageId) return <Notice tone="neutral">{t("lab.noFrameImage")}</Notice>;
  if (link.loading && !link.data) return <Loading />;
  if (link.error || !link.data) return <ErrorView error={link.error} onRetry={link.reload} />;
  return (
    <figure className="space-y-1">
      <div className="relative inline-block max-w-full overflow-hidden rounded-md border border-line bg-surface-2">
        {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download */}
        <img src={link.data.href} alt={alt} width={frame.width} height={frame.height} className="block h-auto max-w-full" />
        <OverlayLayer overlays={overlays} />
      </div>
      <figcaption className="text-xs text-muted">{t("lab.overlayCaption", { count: overlays.length })}</figcaption>
    </figure>
  );
}

/** Why a frame has no OCR text (FT-26): BLOCKED with the tool's remediation, FAILED, TIMEOUT or SKIPPED. */
export function OcrStatusNotice({ frame, capability }: { frame: TimelineFrame; capability: CapabilityReport | null }) {
  const { t, tEnum } = useI18n();
  const status = frame.ocr_status ?? null;
  if (!status || status === "OK") return null;
  if (status === "BLOCKED") {
    return (
      <BlockedNotice
        title={t("lab.ocrBlocked")}
        reason={capability?.detail || t("lab.ocrBlockedReason")}
        remediation={capability?.remediation ?? t("lab.ocrBlockedRemediation")}
      />
    );
  }
  return <Notice tone={status === "SKIPPED" ? "neutral" : "warn"}>{t("lab.ocrStatusNote", { status: tEnum("ocrStatus", status) })}</Notice>;
}

const PROBLEM_KEYS: Record<CorrectionProblem, MessageKey> = {
  textRequired: "lab.correction.err.textRequired",
  textTooLong: "lab.correction.err.textTooLong",
  bboxInvalid: "visual.maskInvalid",
  reasonTooLong: "lab.correction.err.reasonTooLong",
};

/**
 * Manual correction of one OCR/DOM observation (FP-09): confirm, reject, replace the text or set
 * the box. Only a human confirms OCR text; the API records the author. Escape or Cancel returns
 * focus to the action that opened the form.
 */
export function CorrectionForm({
  caseId,
  observation,
  onCorrected,
  onClose,
}: {
  caseId: string;
  observation: VisualObservation;
  onCorrected: (timeline: VisualTimelineOut) => void;
  onClose: () => void;
}) {
  const { t, tEnum } = useI18n();
  const headingId = useId();
  const [action, setAction] = useState<CorrectionAction>("confirm");
  const [text, setText] = useState(observation.text_sanitized);
  const [edges, setEdges] = useState<string[]>((observation.bbox ?? [0, 0, 1, 1]).map(String));
  const [reason, setReason] = useState("");
  const [problems, setProblems] = useState<CorrectionProblem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const actionRef = useRef<HTMLFormElement>(null);
  useEffect(() => {
    actionRef.current?.querySelector("select")?.focus();
  }, []);
  // Escape closes the form from any of its fields (a native listener: the form itself is not a widget).
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  });
  useEffect(() => {
    const form = actionRef.current;
    if (!form) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      closeRef.current();
    };
    form.addEventListener("keydown", onKey);
    return () => form.removeEventListener("keydown", onKey);
  }, []);
  const changed = () => {
    keyRef.current = null;
    setProblems([]);
  };
  const problem = (p: CorrectionProblem) => (problems.includes(p) ? t(PROBLEM_KEYS[p], { max: p === "textTooLong" ? MAX_CORRECTION_TEXT : MAX_CORRECTION_REASON }) : undefined);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const built = buildCorrection(observation.id, action, text, edges, reason);
    setProblems(built.problems);
    if (!built.body) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const next = await api.correctVisualObservation(caseId, { ...built.body, idempotency_key: keyRef.current });
      keyRef.current = null;
      onCorrected(next);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      ref={actionRef}
      onSubmit={submit}
      noValidate
      aria-labelledby={headingId}
      className="space-y-3 rounded-md border border-line bg-surface p-3"
    >
      <h5 id={headingId} className="text-sm font-semibold">
        {t("lab.correction.title", { text: observation.text_sanitized || observation.id })}
      </h5>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <SelectField
          label={t("lab.correction.action")}
          value={action}
          help={t(`lab.correction.help.${action}` as MessageKey)}
          onChange={(e) => {
            changed();
            setAction(e.target.value as CorrectionAction);
          }}
          options={CORRECTION_ACTIONS.map((a) => ({ value: a, label: tEnum("correctionAction", a) }))}
        />
        <TextField
          label={t("lab.correction.reason")}
          help={t("lab.correction.reasonHelp", { max: MAX_CORRECTION_REASON })}
          value={reason}
          error={problem("reasonTooLong")}
          onChange={(e) => {
            changed();
            setReason(e.target.value);
          }}
        />
      </div>
      {action === "replace_text" ? (
        <TextField
          label={t("lab.correction.text")}
          multiline
          rows={2}
          required
          value={text}
          error={problem("textRequired") ?? problem("textTooLong")}
          onChange={(e) => {
            changed();
            setText(e.target.value);
          }}
        />
      ) : null}
      {action === "set_bbox" ? (
        <fieldset>
          <legend className="mb-1 text-sm font-medium">{t("lab.correction.bbox")}</legend>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {(["x0", "y0", "x1", "y1"] as const).map((edge, index) => (
              <TextField
                key={edge}
                label={t(`visual.edge.${edge}`)}
                type="number"
                inputMode="decimal"
                min={0}
                max={1}
                step={0.01}
                value={edges[index] ?? ""}
                onChange={(e) => {
                  changed();
                  setEdges((prev) => prev.map((v, i) => (i === index ? e.target.value : v)));
                }}
              />
            ))}
          </div>
          {problems.includes("bboxInvalid") ? (
            <p className="mt-1 text-xs font-medium text-danger-fg" role="alert">
              {t("lab.correction.err.bbox")}
            </p>
          ) : null}
        </fieldset>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" busy={busy} disabled={busy}>
          {t("lab.correction.submit")}
        </Button>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
      </div>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

/**
 * OCR and DOM observations of one frame: text, review status, confidence, exact evidence, "show on
 * frame" (highlights its box) and, for members with case:write, a manual correction.
 */
export function FrameObservations({
  caseId,
  observations,
  activeId,
  canCorrect,
  onActivate,
  onCorrected,
}: {
  caseId: string;
  observations: VisualObservation[];
  activeId: string | null;
  canCorrect: boolean;
  onActivate: (id: string | null) => void;
  onCorrected: (timeline: VisualTimelineOut) => void;
}) {
  const { t, tEnum, formatNumber } = useI18n();
  const [editing, setEditing] = useState<string | null>(null);
  const openers = useRef(new Map<string, HTMLButtonElement>());
  const close = (id: string) => {
    setEditing(null);
    openers.current.get(id)?.focus();
  };
  if (observations.length === 0) return null;
  return (
    <DataTable
      caption={t("lab.observationsTitle")}
      captionHidden
      headers={["#", t("analysis.col.fact"), t("analysis.col.kind"), t("lab.reviewStatus"), t("lab.ocrConfidence"), t("lab.evidence"), t("common.actions")]}
    >
      {observations.map((o, index) => (
        <tr key={o.id} className={cx(o.id === activeId && "bg-accent-bg", o.status === "rejected" && "text-muted")}>
          <Td className="tabular-nums">{o.bbox ? index + 1 : "—"}</Td>
          <Td className="max-w-md">
            <span>{o.text_sanitized || t("conflict.noText")}</span>
            {(o.word_boxes ?? []).length > 0 ? <span className="block text-xs text-muted">{t("lab.wordCount", { count: (o.word_boxes ?? []).length })}</span> : null}
            {editing === o.id ? (
              <div className="mt-2">
                <CorrectionForm
                  caseId={caseId}
                  observation={o}
                  onClose={() => close(o.id)}
                  onCorrected={(next) => {
                    close(o.id);
                    onCorrected(next);
                  }}
                />
              </div>
            ) : null}
          </Td>
          <Td>{tEnum("visualObservationKind", o.kind)}</Td>
          <Td>
            <Badge tone={o.status === "confirmed" || o.status === "corrected" ? "ok" : o.status === "rejected" ? "danger" : "neutral"}>
              {tEnum("observationStatus", o.status ?? "auto")}
            </Badge>
          </Td>
          <Td className="text-xs tabular-nums">
            {typeof o.confidence === "number" ? formatNumber(o.confidence > 1 ? o.confidence / 100 : o.confidence, { style: "percent", maximumFractionDigits: 0 }) : "—"}
            <span className="mt-1 block">
              <EnumBadge kind="confidence" value={o.confidence_class ?? "UNCERTAIN"} />
            </span>
          </Td>
          <Td>
            <EvidenceRef artifactId={o.evidence.artifact_id} locator={o.evidence.locator} />
          </Td>
          <Td>
            <div className="flex flex-col gap-1">
              {o.bbox ? (
                <Button className="px-2 py-0.5 text-xs" aria-pressed={o.id === activeId} onClick={() => onActivate(o.id === activeId ? null : o.id)} aria-label={t("lab.highlightNamed", { n: index + 1 })}>
                  {t("lab.highlight")}
                </Button>
              ) : null}
              {canCorrect ? (
                <Button
                  ref={(node) => {
                    if (node) openers.current.set(o.id, node);
                    else openers.current.delete(o.id);
                  }}
                  className="px-2 py-0.5 text-xs"
                  aria-expanded={editing === o.id}
                  onClick={() => setEditing(editing === o.id ? null : o.id)}
                  aria-label={t("lab.correctNamed", { n: index + 1 })}
                >
                  {t("lab.correct")}
                </Button>
              ) : null}
            </div>
          </Td>
        </tr>
      ))}
    </DataTable>
  );
}

export function NoObservations({ frame }: { frame: TimelineFrame }) {
  const { t } = useI18n();
  return <EmptyState>{frame.ocr_status && frame.ocr_status !== "OK" ? t("lab.noObservationsBlocked") : t("lab.noFrameObservations")}</EmptyState>;
}
