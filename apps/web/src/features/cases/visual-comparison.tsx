"use client";

import { useId, useState } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Button, EmptyState, EnumBadge, JsonView, KeyValues, Loading, Notice, Panel, ShortId, cx } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { proxiedDownloadHref } from "@/lib/api/download";
import { type VisualComparisonOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

type Slot = "expected" | "actual" | "diff";
interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * Normalizes a changed-region record into a [0..1] box. Accepts `bbox` (normalized, like evidence
 * locators) or pixel `x/y/width/height` relative to the viewport; anything else is listed only.
 */
export function regionBox(region: Record<string, unknown>, viewport: [number, number] | null | undefined): Box | null {
  const bbox = region.bbox;
  if (Array.isArray(bbox) && bbox.length === 4 && bbox.every((n) => typeof n === "number")) {
    const [x0, y0, x1, y1] = bbox as number[];
    if ([x0, y0, x1, y1].every((n) => n !== undefined && n >= 0 && n <= 1)) {
      return { x: x0!, y: y0!, w: Math.max(0, x1! - x0!), h: Math.max(0, y1! - y0!) };
    }
  }
  const { x, y, width, height } = region as Record<string, unknown>;
  if (viewport && [x, y, width, height].every((n) => typeof n === "number")) {
    const [vw, vh] = viewport;
    if (vw > 0 && vh > 0) return { x: (x as number) / vw, y: (y as number) / vh, w: (width as number) / vw, h: (height as number) / vh };
  }
  return null;
}

function RegionOverlay({ boxes }: { boxes: Box[] }) {
  return (
    <>
      {boxes.map((box, i) => (
        <span
          key={i}
          aria-hidden="true"
          className="pointer-events-none absolute border-2 border-danger-solid"
          style={{ left: `${box.x * 100}%`, top: `${box.y * 100}%`, width: `${box.w * 100}%`, height: `${box.h * 100}%` }}
        />
      ))}
    </>
  );
}

function ComparisonImages({ comparison }: { comparison: VisualComparisonOut }) {
  const { t } = useI18n();
  const opacityId = useId();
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
  const boxes = (comparison.regions ?? [])
    .map((r) => regionBox(r, comparison.viewport))
    .filter((b): b is Box => b !== null);

  const load = async () => {
    setBusy(true);
    setError(null);
    try {
      const next: Partial<Record<Slot, string>> = {};
      for (const [slot, id] of ids) {
        if (!id) continue;
        const link = await api.createDownloadLink(id);
        const href = proxiedDownloadHref(link.url);
        if (!href) throw new Error(t("capsule.badLink"));
        next[slot] = href;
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
            <input type="radio" name="visual-mode" checked={mode === "side"} onChange={() => setMode("side")} />
            {t("visual.sideBySide")}
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" name="visual-mode" checked={mode === "overlay"} onChange={() => setMode("overlay")} />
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
                  {slot !== "expected" ? <RegionOverlay boxes={boxes} /> : null}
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
            <RegionOverlay boxes={boxes} />
          </div>
          <figcaption className="text-xs text-muted">
            {label("expected")} / {label("actual")} ({opacity}%)
          </figcaption>
        </figure>
      ) : null}
    </div>
  );
}

export function VisualComparison({ caseId }: { caseId: string }) {
  const { t, formatNumber } = useI18n();
  const comparison = useResource(`visual:${caseId}`, (signal) => api.getVisualComparison(caseId, { signal }));
  if (comparison.loading) return <Loading />;
  if (isNotFound(comparison.error)) return <EmptyState>{t("visual.none")}</EmptyState>;
  if (comparison.error || !comparison.data) return <ErrorView error={comparison.error} onRetry={comparison.reload} />;
  const data = comparison.data;
  return (
    <div className="space-y-4">
      <Notice tone="info">{t("visual.disclaimer")}</Notice>
      <Panel title={t("visual.title")}>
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
          ]}
        />
        <div className="mt-4">
          <ComparisonImages comparison={data} />
        </div>
      </Panel>
      {(data.dom_differences ?? []).length > 0 ? (
        <Panel title={t("visual.dom")}>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(data.dom_differences ?? []).map((d, i) => (
              <li key={i}>{d}</li>
            ))}
          </ul>
        </Panel>
      ) : null}
      {(data.regions ?? []).length > 0 ? (
        <Panel title={t("visual.regions")}>
          <JsonView value={data.regions} />
        </Panel>
      ) : null}
      {(data.notes ?? []).length > 0 ? (
        <Panel title={t("visual.notes")}>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(data.notes ?? []).map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </div>
  );
}
