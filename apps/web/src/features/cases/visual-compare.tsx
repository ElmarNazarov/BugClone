// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useRef, useState, type FormEvent } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, KeyValues, Loading, Notice, SelectField, ShortId, Td, TextField } from "@/components/ui";
import { EvidenceRef } from "@/features/cases/evidence-ref";
import { MaskEditor, OverlayLayer, parseMasks, type MaskDraft, type Overlay } from "@/features/cases/visual-comparison";
import { boxOverlay, FrameImage, frameTitle } from "@/features/cases/visual-frames";
import { defaultPair, MAX_OVERLAY_MASKS, type NormalizedBox } from "@/features/cases/visual-model";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { artifactLink } from "@/lib/api/download";
import { api } from "@/lib/api/endpoints";
import { type Overlay as TimelineOverlay, type OverlayOut, type TimelineFrame, type VisualDifference } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

function DiffImage({ artifactId, alt, overlays }: { artifactId: string; alt: string; overlays: Overlay[] }) {
  const link = useResource(`diff-image:${artifactId}`, () => artifactLink(artifactId));
  if (link.loading && !link.data) return <Loading />;
  if (link.error || !link.data) return <ErrorView error={link.error} onRetry={link.reload} />;
  return (
    <div className="relative inline-block max-w-full overflow-hidden rounded-md border border-line bg-surface-2">
      {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download */}
      <img src={link.data.href} alt={alt} className="block h-auto max-w-full" />
      <OverlayLayer overlays={overlays} />
    </div>
  );
}

/**
 * Expected / actual / difference of one frame pair (FP-09): pixel statistics, changed regions drawn
 * on the actual frame, OCR text differences and the exact evidence of both frames. A difference is
 * evidence for a human, never a verdict (DT-07).
 */
export function DifferenceView({ difference, frames }: { difference: VisualDifference; frames: TimelineFrame[] }) {
  const { t, tEnum, formatDuration, formatNumber } = useI18n();
  const [showImages, setShowImages] = useState(false);
  const headingId = useId();
  const byId = new Map(frames.map((f) => [f.id, f]));
  const expected = byId.get(difference.expected_frame_id);
  const actual = byId.get(difference.actual_frame_id);
  const name = (frame: TimelineFrame | undefined, id: string) => (frame ? frameTitle(frame, t, tEnum, formatDuration) : id);
  const regions = difference.regions ?? [];
  const regionOverlays = regions.flatMap((r, i) => boxOverlay(r, `R${i + 1}`, "region"));
  const maskOverlays = (difference.masks ?? []).flatMap((m, i) => boxOverlay(m, `M${i + 1}`, "mask"));
  const pct = (n: number) => formatNumber(n, { style: "percent", maximumFractionDigits: 1 });
  const texts = difference.text_differences ?? [];
  return (
    <article className="space-y-3 rounded-md border border-line p-3" aria-labelledby={headingId}>
      <h4 id={headingId} className="text-sm font-semibold">{t("lab.diff.title", { expected: name(expected, difference.expected_frame_id), actual: name(actual, difference.actual_frame_id) })}</h4>
      {!difference.comparable ? (
        <Notice tone="warn" title={t("lab.diff.notComparable")}>
          {difference.reason || t("lab.diff.notComparableHelp")}
        </Notice>
      ) : null}
      <KeyValues
        items={[
          [t("lab.diff.identical"), difference.identical === true ? t("common.yes") : difference.identical === false ? t("common.no") : "—"],
          [t("visual.pixelRatio"), typeof difference.diff_ratio === "number" ? formatNumber(difference.diff_ratio, { style: "percent", maximumFractionDigits: 2 }) : "—"],
          typeof difference.differing_pixels === "number"
            ? [t("lab.diff.pixels"), t("lab.diff.pixelsOf", { differing: formatNumber(difference.differing_pixels), compared: formatNumber(difference.compared_pixels ?? 0) })]
            : null,
          [t("visual.threshold"), String(difference.threshold ?? 0)],
          [t("visual.masksApplied"), String((difference.masks ?? []).length)],
          [t("visual.expected"), <EvidenceRef key="e" artifactId={difference.expected.artifact_id} locator={difference.expected.locator} />],
          [t("visual.actual"), <EvidenceRef key="a" artifactId={difference.actual.artifact_id} locator={difference.actual.locator} />],
          difference.diff_artifact_id
            ? [t("visual.diff"), <ArtifactDownloadButton key="d" artifactId={difference.diff_artifact_id} fileName={`diff-${difference.id}.png`} label={t("lab.diff.download")} compact />]
            : null,
        ]}
      />
      {regions.length > 0 ? (
        <DataTable caption={t("visual.regions")} captionHidden headers={[t("visual.region"), t("visual.position")]}>
          {regions.map((r, i) => (
            <tr key={i}>
              <Td className="font-medium">R{i + 1}</Td>
              <Td className="text-xs tabular-nums">{t("visual.boxText", { x: pct(r[0]), y: pct(r[1]), w: pct(Math.max(0, r[2] - r[0])), h: pct(Math.max(0, r[3] - r[1])) })}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      {texts.length > 0 ? (
        <DataTable caption={t("lab.diff.texts")} headers={[t("lab.diff.textKind"), t("visual.expected"), t("visual.actual")]}>
          {texts.map((d, i) => (
            <tr key={i}>
              <Td>
                <Badge tone={d.kind === "changed" ? "warn" : "neutral"}>{tEnum("textDifference", d.kind)}</Badge>
              </Td>
              <Td>{d.expected ?? "—"}</Td>
              <Td>{d.actual ?? "—"}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      {difference.comparable && (expected || actual || difference.diff_artifact_id) ? (
        showImages ? (
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {expected ? (
              <div>
                <p className="mb-1 text-xs font-medium">{t("visual.expected")}</p>
                <FrameImage frame={expected} overlays={maskOverlays} alt={t("lab.diff.expectedAlt", { name: name(expected, difference.expected_frame_id) })} />
              </div>
            ) : null}
            {actual ? (
              <div>
                <p className="mb-1 text-xs font-medium">{t("visual.actual")}</p>
                <FrameImage frame={actual} overlays={[...regionOverlays, ...maskOverlays]} alt={t("lab.diff.actualAlt", { name: name(actual, difference.actual_frame_id), count: regions.length })} />
              </div>
            ) : null}
            {difference.diff_artifact_id ? (
              <div>
                <p className="mb-1 text-xs font-medium">{t("visual.diff")}</p>
                <DiffImage artifactId={difference.diff_artifact_id} alt={t("lab.diff.diffAlt", { count: regions.length })} overlays={regionOverlays} />
              </div>
            ) : null}
          </div>
        ) : (
          <Button onClick={() => setShowImages(true)}>{t("visual.load")}</Button>
        )
      ) : null}
      <p className="text-xs text-muted">{t("lab.diff.notVerdict")}</p>
    </article>
  );
}

/**
 * Expected/actual comparison of two frames with masks and a tolerance
 * (`POST /cases/{id}/visual-timeline/overlays` with `compare`); the stored difference and overlay
 * images come back as artifacts.
 */
export function ComparePanel({ caseId, frames, onOverlays }: { caseId: string; frames: TimelineFrame[]; onOverlays: (out: OverlayOut) => void }) {
  const { t, tEnum, formatDuration } = useI18n();
  const initial = defaultPair(frames);
  const [expected, setExpected] = useState(initial.expected);
  const [actual, setActual] = useState(initial.actual);
  const [threshold, setThreshold] = useState("0");
  const [maskDrafts, setMaskDrafts] = useState<MaskDraft[]>([]);
  const [invalidMasks, setInvalidMasks] = useState<number[]>([]);
  const [errors, setErrors] = useState<{ pair?: string; threshold?: string }>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<OverlayOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const resultRef = useRef<HTMLDivElement>(null);
  const reset = () => {
    keyRef.current = null;
  };
  const options = frames.map((f, i) => ({ value: f.id, label: `${i + 1}. ${frameTitle(f, t, tEnum, formatDuration)}` }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const found: { pair?: string; threshold?: string } = {};
    if (!expected || !actual || expected === actual) found.pair = t("lab.compare.pairInvalid");
    const tolerance = /^\d+$/.test(threshold.trim()) ? Number(threshold) : Number.NaN;
    if (!Number.isInteger(tolerance) || tolerance < 0 || tolerance > 255) found.threshold = t("visual.thresholdInvalid");
    const parsed = parseMasks(maskDrafts);
    setInvalidMasks(parsed.invalid);
    setErrors(found);
    if (found.pair || found.threshold || parsed.invalid.length > 0) return;
    const masks = parsed.masks.map((m) => [...m] as NormalizedBox);
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const out = await api.createVisualOverlays(caseId, {
        frame_ids: [expected, actual],
        masks,
        compare: { expected_frame_id: expected, actual_frame_id: actual, masks, threshold: tolerance },
        idempotency_key: keyRef.current,
      });
      keyRef.current = null;
      setResult(out);
      onOverlays(out);
      resultRef.current?.focus();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (frames.length < 2) return <EmptyState>{t("lab.compare.needTwo")}</EmptyState>;
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted">{t("lab.compare.help")}</p>
      <form onSubmit={submit} noValidate className="space-y-3">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <SelectField
            label={t("visual.expected")}
            value={expected}
            error={errors.pair}
            onChange={(e) => {
              reset();
              setExpected(e.target.value);
            }}
            options={options}
          />
          <SelectField
            label={t("visual.actual")}
            value={actual}
            onChange={(e) => {
              reset();
              setActual(e.target.value);
            }}
            options={options}
          />
          <TextField
            label={t("visual.threshold")}
            help={t("visual.thresholdHelp")}
            type="number"
            inputMode="numeric"
            min={0}
            max={255}
            value={threshold}
            error={errors.threshold}
            onChange={(e) => {
              reset();
              setThreshold(e.target.value);
            }}
          />
        </div>
        <MaskEditor
          masks={maskDrafts}
          invalid={invalidMasks}
          max={MAX_OVERLAY_MASKS}
          onChange={(next) => {
            reset();
            setMaskDrafts(next);
          }}
        />
        <Button type="submit" variant="primary" busy={busy} disabled={busy}>
          {result ? t("visual.compareAgain") : t("visual.compare")}
        </Button>
      </form>
      {error ? <ErrorView error={error} /> : null}
      <div ref={resultRef} tabIndex={-1} className="space-y-3 outline-none">
        {result ? (
          <>
            {(result.notes ?? []).length > 0 ? (
              <Notice tone="neutral" title={t("visual.notes")}>
                <ul className="list-disc pl-5">
                  {(result.notes ?? []).map((n, i) => (
                    <li key={i}>{n}</li>
                  ))}
                </ul>
              </Notice>
            ) : null}
            {(result.differences ?? []).length === 0 ? <EmptyState>{t("lab.compare.noDifference")}</EmptyState> : null}
            {(result.differences ?? []).map((d) => (
              <DifferenceView key={d.id} difference={d} frames={frames} />
            ))}
          </>
        ) : null}
      </div>
    </div>
  );
}

/** Rendered overlay images (OCR, grounding, difference and mask boxes) per frame, as artifacts. */
export function OverlaysPanel({
  caseId,
  overlays,
  frames,
  onOverlays,
}: {
  caseId: string;
  overlays: TimelineOverlay[];
  frames: TimelineFrame[];
  onOverlays: (out: OverlayOut) => void;
}) {
  const { t, tEnum, formatDuration } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const keyRef = useRef<string | null>(null);
  const byId = new Map(frames.map((f) => [f.id, f]));
  const render = async () => {
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const out = await api.createVisualOverlays(caseId, { frame_ids: [], masks: [], idempotency_key: keyRef.current });
      keyRef.current = null;
      setNotes(out.notes ?? []);
      onOverlays(out);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted">{t("lab.overlays.help")}</p>
      <Button onClick={render} busy={busy} disabled={busy || frames.length === 0}>
        {busy ? t("lab.overlays.rendering") : t("lab.overlays.render")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
      {notes.length > 0 ? (
        <Notice tone="neutral" live>
          <ul className="list-disc pl-5">
            {notes.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </Notice>
      ) : null}
      {overlays.length === 0 ? (
        <EmptyState>{t("lab.overlays.none")}</EmptyState>
      ) : (
        <DataTable caption={t("lab.overlays.title")} captionHidden headers={[t("lab.ground.frame"), t("lab.overlays.boxes"), t("lab.overlays.legend"), t("common.download")]}>
          {overlays.map((o, index) => {
            const frame = byId.get(o.frame_id);
            const frameName = frame ? frameTitle(frame, t, tEnum, formatDuration) : o.frame_id;
            return (
              <tr key={`${o.frame_id}:${index}`}>
                <Td className="text-xs">{frame ? frameName : <ShortId value={o.frame_id} />}</Td>
                <Td className="tabular-nums">{o.boxes}</Td>
                <Td className="text-xs">
                  {Object.entries(o.legend ?? {})
                    .map(([key, value]) => `${key}: ${value}`)
                    .join(" · ") || "—"}
                </Td>
                <Td>
                  {o.artifact_id ? (
                    <ArtifactDownloadButton
                      artifactId={o.artifact_id}
                      fileName={`overlay-${o.frame_id}.png`}
                      label={t("lab.overlays.download")}
                      ariaLabel={t("evidence.downloadNamed", { label: t("lab.overlays.download"), id: frameName })}
                      compact
                    />
                  ) : (
                    <span className="text-xs text-muted">{t("lab.overlays.notStored")}</span>
                  )}
                </Td>
              </tr>
            );
          })}
        </DataTable>
      )}
    </div>
  );
}
