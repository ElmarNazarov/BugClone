// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useState, type FormEvent } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Button, DataTable, EmptyState, EnumBadge, KeyValues, Loading, Notice, Panel, SelectField, ShortId, Td, TextField, cx } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { artifactLink } from "@/lib/api/download";
import { api } from "@/lib/api/endpoints";
import { type ArtifactOut, type VisualComparisonOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

type Slot = "expected" | "actual" | "diff";
export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
export type NormalizedBox = readonly [number, number, number, number];

function isUnit(n: unknown): n is number {
  return typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= 1;
}

export function fromEdges(edges: readonly number[]): Box | null {
  const [x0, y0, x1, y1] = edges;
  if (![x0, y0, x1, y1].every(isUnit)) return null;
  return { x: x0!, y: y0!, w: Math.max(0, x1! - x0!), h: Math.max(0, y1! - y0!) };
}

/**
 * Normalizes a changed-region record into a [0..1] box. Accepts `{box: [x0,y0,x1,y1], unit:
 * "normalized"}` (the visual-comparison API), `bbox` edges (evidence locators), `{box, unit: "px"}`
 * or pixel `x/y/width/height` relative to the viewport; anything else is listed only.
 */
export function regionBox(region: Record<string, unknown>, viewport: readonly [number, number] | null | undefined): Box | null {
  const edges = Array.isArray(region.box) ? region.box : Array.isArray(region.bbox) ? region.bbox : null;
  if (edges && edges.length === 4 && edges.every((n) => typeof n === "number")) {
    const numbers = edges as number[];
    if (region.unit === "px") {
      if (!viewport || viewport[0] <= 0 || viewport[1] <= 0) return null;
      const [vw, vh] = viewport;
      return fromEdges([numbers[0]! / vw, numbers[1]! / vh, numbers[2]! / vw, numbers[3]! / vh]);
    }
    return fromEdges(numbers);
  }
  const { x, y, width, height } = region;
  if (viewport && [x, y, width, height].every((n) => typeof n === "number")) {
    const [vw, vh] = viewport;
    if (vw > 0 && vh > 0) return { x: (x as number) / vw, y: (y as number) / vh, w: (width as number) / vw, h: (height as number) / vh };
  }
  return null;
}

export function boxEdges(box: Box): NormalizedBox {
  const round = (n: number) => Math.round(n * 10_000) / 10_000;
  return [round(box.x), round(box.y), round(Math.min(1, box.x + box.w)), round(Math.min(1, box.y + box.h))];
}

export interface Overlay {
  box: Box;
  label: string;
  tone: "region" | "mask" | "observation" | "active" | "word";
}

const OVERLAY_CLASS: Record<Overlay["tone"], string> = {
  region: "border-2 border-danger-solid",
  mask: "border-2 border-dashed border-warn-solid bg-warn-bg/40",
  observation: "border border-accent",
  active: "border-[3px] border-accent bg-accent-bg/30",
  word: "border border-dotted border-accent",
};

/** Numbered overlays drawn over an image; the numbers match the accessible lists next to it. */
export function OverlayLayer({ overlays }: { overlays: Overlay[] }) {
  return (
    <>
      {overlays.map((overlay, i) => (
        <span
          key={i}
          aria-hidden="true"
          className={cx("pointer-events-none absolute", OVERLAY_CLASS[overlay.tone])}
          style={{ left: `${overlay.box.x * 100}%`, top: `${overlay.box.y * 100}%`, width: `${overlay.box.w * 100}%`, height: `${overlay.box.h * 100}%` }}
        >
          {overlay.label ? <span className="absolute -top-px left-0 -translate-y-full rounded-t bg-fg px-1 text-[10px] leading-4 text-bg">{overlay.label}</span> : null}
        </span>
      ))}
    </>
  );
}

function ComparisonImages({ comparison, masks }: { comparison: VisualComparisonOut; masks: readonly NormalizedBox[] }) {
  const { t } = useI18n();
  const opacityId = useId();
  const modeName = useId();
  const [urls, setUrls] = useState<Partial<Record<Slot, string>>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [mode, setMode] = useState<"side" | "overlay">("side");
  const [opacity, setOpacity] = useState(50);
  const ids: Array<[Slot, string | null | undefined]> = [
    ["expected", comparison.expected_artifact_id],
    ["actual", comparison.actual_artifact_id],
    ["diff", comparison.diff_artifact_id],
  ];
  const regionOverlays: Overlay[] = (comparison.regions ?? [])
    .map((r) => regionBox(r, comparison.viewport))
    .flatMap((box, i) => (box ? [{ box, label: `R${i + 1}`, tone: "region" as const }] : []));
  const maskOverlays: Overlay[] = masks.flatMap((m, i) => {
    const box = fromEdges(m);
    return box ? [{ box, label: `M${i + 1}`, tone: "mask" as const }] : [];
  });

  const load = async () => {
    setBusy(true);
    setError(null);
    try {
      const next: Partial<Record<Slot, string>> = {};
      for (const [slot, id] of ids) {
        if (!id) continue;
        next[slot] = (await artifactLink(id)).href;
      }
      setUrls(next);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const label = (slot: Slot) => t(`visual.${slot}`);
  const hasImages = Object.keys(urls).length > 0;

  if (!ids.some(([, id]) => id)) return null;
  return (
    <div className="space-y-3">
      {!hasImages ? (
        <Button onClick={load} busy={busy} disabled={busy}>
          {busy ? t("visual.loading") : t("visual.load")}
        </Button>
      ) : (
        <fieldset className="flex flex-wrap items-center gap-4 text-sm">
          <legend className="sr-only">{t("visual.mode")}</legend>
          <label className="flex items-center gap-1.5">
            <input type="radio" name={modeName} checked={mode === "side"} onChange={() => setMode("side")} />
            {t("visual.sideBySide")}
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" name={modeName} checked={mode === "overlay"} onChange={() => setMode("overlay")} />
            {t("visual.overlay")}
          </label>
          {mode === "overlay" ? (
            <span className="flex items-center gap-2">
              <label htmlFor={opacityId}>{t("visual.opacity")}</label>
              <input
                id={opacityId}
                type="range"
                min={0}
                max={100}
                value={opacity}
                onChange={(e) => setOpacity(Number(e.target.value))}
                aria-valuetext={`${opacity}%`}
              />
            </span>
          ) : null}
        </fieldset>
      )}
      {error ? <ErrorView error={error} /> : null}
      {hasImages && mode === "side" ? (
        <div className={cx("grid gap-3", urls.diff ? "md:grid-cols-3" : "md:grid-cols-2")}>
          {ids.map(([slot]) =>
            urls[slot] ? (
              <figure key={slot} className="space-y-1">
                <div className="relative overflow-hidden rounded-md border border-line bg-surface-2">
                  {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download, not optimizable */}
                  <img src={urls[slot]} alt={t("visual.imageAlt", { label: label(slot) })} className="block h-auto w-full" />
                  <OverlayLayer overlays={slot === "expected" ? maskOverlays : [...regionOverlays, ...maskOverlays]} />
                </div>
                <figcaption className="text-xs font-medium text-muted">{label(slot)}</figcaption>
              </figure>
            ) : null,
          )}
        </div>
      ) : null}
      {hasImages && mode === "overlay" && urls.expected && urls.actual ? (
        <figure className="space-y-1">
          <div className="relative max-w-3xl overflow-hidden rounded-md border border-line bg-surface-2">
            {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download */}
            <img src={urls.expected} alt={t("visual.imageAlt", { label: label("expected") })} className="block h-auto w-full" />
            {/* eslint-disable-next-line @next/next/no-img-element -- authenticated same-origin download */}
            <img
              src={urls.actual}
              alt={t("visual.imageAlt", { label: label("actual") })}
              className="absolute inset-0 h-full w-full"
              style={{ opacity: opacity / 100 }}
            />
            <OverlayLayer overlays={[...regionOverlays, ...maskOverlays]} />
          </div>
          <figcaption className="text-xs text-muted">
            {label("expected")} / {label("actual")} ({opacity}%)
          </figcaption>
        </figure>
      ) : null}
    </div>
  );
}

export const MAX_MASKS = 16;

export interface MaskDraft {
  x0: string;
  y0: string;
  x1: string;
  y1: string;
}

/** Validates the manual mask boxes (normalized, x0 < x1, y0 < y1), the API rejects anything else. */
export function parseMasks(drafts: readonly MaskDraft[]): { masks: NormalizedBox[]; invalid: number[] } {
  const masks: NormalizedBox[] = [];
  const invalid: number[] = [];
  drafts.forEach((draft, index) => {
    const values = [draft.x0, draft.y0, draft.x1, draft.y1].map((v) => (v.trim() === "" ? Number.NaN : Number(v)));
    const [x0, y0, x1, y1] = values;
    if (values.every(isUnit) && x0! < x1! && y0! < y1!) masks.push([x0!, y0!, x1!, y1!]);
    else invalid.push(index);
  });
  return { masks, invalid };
}

export function MaskEditor({
  masks,
  onChange,
  invalid,
  max = MAX_MASKS,
}: {
  masks: MaskDraft[];
  onChange: (next: MaskDraft[]) => void;
  invalid: readonly number[];
  max?: number;
}) {
  const { t } = useI18n();
  const set = (index: number, patch: Partial<MaskDraft>) => onChange(masks.map((m, i) => (i === index ? { ...m, ...patch } : m)));
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">{t("visual.masks")}</legend>
      <p className="text-xs text-muted">{t("visual.masksHelp")}</p>
      {masks.length === 0 ? <p className="text-sm text-muted">{t("visual.noMasks")}</p> : null}
      <ol className="space-y-2">
        {masks.map((mask, index) => (
          <li key={index} className="rounded-md border border-line p-2">
            <fieldset>
              <legend className="mb-1 text-xs font-medium">{t("visual.maskN", { n: index + 1 })}</legend>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                {(["x0", "y0", "x1", "y1"] as const).map((edge) => (
                  <TextField
                    key={edge}
                    label={t(`visual.edge.${edge}`)}
                    type="number"
                    inputMode="decimal"
                    min={0}
                    max={1}
                    step={0.01}
                    value={mask[edge]}
                    onChange={(e) => set(index, { [edge]: e.target.value })}
                  />
                ))}
                <Button className="self-end" onClick={() => onChange(masks.filter((_, i) => i !== index))} aria-label={t("visual.removeMaskN", { n: index + 1 })}>
                  {t("visual.removeMask")}
                </Button>
              </div>
              {invalid.includes(index) ? (
                <p className="mt-1 text-xs font-medium text-danger-fg" role="alert">
                  {t("visual.maskInvalid")}
                </p>
              ) : null}
            </fieldset>
          </li>
        ))}
      </ol>
      <Button onClick={() => onChange([...masks, { x0: "0", y0: "0", x1: "0.1", y1: "0.1" }])} disabled={masks.length >= max}>
        {t("visual.addMask")}
      </Button>
    </fieldset>
  );
}

function RegionsTable({ comparison, onMask }: { comparison: VisualComparisonOut; onMask: (box: Box) => void }) {
  const { t, formatNumber } = useI18n();
  const regions = comparison.regions ?? [];
  const pct = (n: number) => formatNumber(n, { style: "percent", maximumFractionDigits: 1 });
  return (
    <DataTable caption={t("visual.regions")} captionHidden headers={[t("visual.region"), t("visual.position"), t("common.details"), t("common.actions")]}>
      {regions.map((region, index) => {
        const box = regionBox(region, comparison.viewport);
        const { box: _box, bbox: _bbox, unit: _unit, ...rest } = region;
        return (
          <tr key={index}>
            <Td className="font-medium">R{index + 1}</Td>
            <Td className="text-xs tabular-nums">
              {box ? t("visual.boxText", { x: pct(box.x), y: pct(box.y), w: pct(box.w), h: pct(box.h) }) : t("visual.noBox")}
            </Td>
            <Td className="text-xs">{Object.keys(rest).length > 0 ? JSON.stringify(rest) : "—"}</Td>
            <Td>
              {box ? (
                <Button className="px-2 py-0.5 text-xs" onClick={() => onMask(box)} aria-label={t("visual.maskRegionN", { n: index + 1 })}>
                  {t("visual.maskRegion")}
                </Button>
              ) : null}
            </Td>
          </tr>
        );
      })}
    </DataTable>
  );
}

function ComparisonResult({ data, masks, onMask }: { data: VisualComparisonOut; masks: readonly NormalizedBox[]; onMask: (box: Box) => void }) {
  const { t, formatNumber } = useI18n();
  return (
    <div className="space-y-4">
      <KeyValues
        items={[
          [t("visual.conclusion"), <EnumBadge key="c" kind="conclusion" value={data.conclusion ?? "INCONCLUSIVE"} />],
          [
            t("visual.pixelRatio"),
            data.pixel_diff_ratio === null || data.pixel_diff_ratio === undefined
              ? "—"
              : formatNumber(data.pixel_diff_ratio, { style: "percent", maximumFractionDigits: 2 }),
          ],
          [t("visual.viewport"), data.viewport ? `${data.viewport[0]} × ${data.viewport[1]}` : "—"],
          [t("visual.expected"), <ShortId key="e" value={data.expected_artifact_id} />],
          [t("visual.actual"), <ShortId key="a" value={data.actual_artifact_id} />],
          [t("visual.diff"), <ShortId key="d" value={data.diff_artifact_id} />],
          [t("visual.masksApplied"), String(masks.length)],
        ]}
      />
      {data.conclusion === "INCONCLUSIVE" && (data.notes ?? []).length > 0 ? (
        <Notice tone="warn" title={t("visual.inconclusive")}>
          <ul className="list-disc pl-5">
            {(data.notes ?? []).map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </Notice>
      ) : null}
      <ComparisonImages key={`${data.expected_artifact_id}:${data.actual_artifact_id}:${data.diff_artifact_id}`} comparison={data} masks={masks} />
      {(data.regions ?? []).length > 0 ? (
        <section className="space-y-2">
          <h4 className="text-sm font-semibold">{t("visual.regions")}</h4>
          <RegionsTable comparison={data} onMask={onMask} />
        </section>
      ) : null}
      {(data.dom_differences ?? []).length > 0 ? (
        <section className="space-y-2">
          <h4 className="text-sm font-semibold">{t("visual.dom")}</h4>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(data.dom_differences ?? []).map((d, i) => (
              <li key={i}>{d}</li>
            ))}
          </ul>
        </section>
      ) : null}
      {data.conclusion !== "INCONCLUSIVE" && (data.notes ?? []).length > 0 ? (
        <section className="space-y-2">
          <h4 className="text-sm font-semibold">{t("visual.notes")}</h4>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(data.notes ?? []).map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}

const DEFAULT_PAIR = "";

/**
 * Expected / actual / difference through `GET /cases/{id}/visual-comparison` (FP-09, FR-16): choose
 * the pair (default: latest reference vs latest screenshot), mask irrelevant regions by hand and set
 * a per-channel tolerance. The server never resizes; different sizes answer INCONCLUSIVE.
 */
export function VisualComparison({ caseId, images = [] }: { caseId: string; images?: ArtifactOut[] }) {
  const { t, tEnum } = useI18n();
  const [expected, setExpected] = useState(DEFAULT_PAIR);
  const [actual, setActual] = useState(DEFAULT_PAIR);
  const [maskDrafts, setMaskDrafts] = useState<MaskDraft[]>([]);
  const [threshold, setThreshold] = useState("0");
  const [invalid, setInvalid] = useState<number[]>([]);
  const [thresholdError, setThresholdError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [custom, setCustom] = useState<{ data: VisualComparisonOut; masks: NormalizedBox[] } | null>(null);
  // The default pair (latest reference vs latest screenshot, no masks) is compared on open.
  const initial = useResource(`visual:${caseId}`, (signal) => api.getVisualComparison(caseId, { signal }));
  const result = custom ?? (initial.data ? { data: initial.data, masks: [] as NormalizedBox[] } : null);
  const loadError = custom ? null : initial.error;

  const options = [
    { value: DEFAULT_PAIR, label: t("visual.latestDefault") },
    ...images.map((a) => ({ value: a.id, label: `${a.original_name ?? a.id} · ${tEnum("artifactRole", a.role)}` })),
  ];

  const compare = async (event?: FormEvent) => {
    event?.preventDefault();
    const { masks, invalid: bad } = parseMasks(maskDrafts);
    setInvalid(bad);
    const tolerance = Number(threshold);
    const thresholdOk = Number.isInteger(tolerance) && tolerance >= 0 && tolerance <= 255;
    setThresholdError(thresholdOk ? null : t("visual.thresholdInvalid"));
    if (bad.length > 0 || !thresholdOk) return;
    setBusy(true);
    setError(null);
    try {
      const data = await api.getVisualComparison(caseId, { expected: expected || null, actual: actual || null, masks, threshold: tolerance });
      setCustom({ data, masks });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const maskRegion = (box: Box) => {
    const [x0, y0, x1, y1] = boxEdges(box);
    setMaskDrafts((prev) => (prev.length >= MAX_MASKS ? prev : [...prev, { x0: String(x0), y0: String(y0), x1: String(x1), y1: String(y1) }]));
  };

  return (
    <Panel title={t("visual.title")} headingLevel={3}>
      <div className="space-y-4">
        <Notice tone="info">{t("visual.disclaimer")}</Notice>
        <form onSubmit={compare} className="space-y-3" noValidate>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <SelectField label={t("visual.expected")} value={expected} onChange={(e) => setExpected(e.target.value)} options={options} />
            <SelectField label={t("visual.actual")} value={actual} onChange={(e) => setActual(e.target.value)} options={options} />
            <TextField
              label={t("visual.threshold")}
              help={t("visual.thresholdHelp")}
              type="number"
              inputMode="numeric"
              min={0}
              max={255}
              value={threshold}
              error={thresholdError ?? undefined}
              onChange={(e) => setThreshold(e.target.value)}
            />
          </div>
          <MaskEditor masks={maskDrafts} onChange={setMaskDrafts} invalid={invalid} />
          <Button type="submit" variant="primary" busy={busy} disabled={busy}>
            {result ? t("visual.compareAgain") : t("visual.compare")}
          </Button>
        </form>
        {isNotFound(error ?? loadError) ? (
          <EmptyState>{t("visual.none")}</EmptyState>
        ) : error ? (
          <ErrorView error={error} />
        ) : loadError ? (
          <ErrorView error={loadError} onRetry={initial.reload} />
        ) : null}
        {(busy || initial.loading) && !result ? <Loading /> : null}
        {result ? <ComparisonResult data={result.data} masks={result.masks} onMask={maskRegion} /> : null}
      </div>
    </Panel>
  );
}
