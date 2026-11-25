"use client";

import { Notice, ShortId } from "@/components/ui";
import { describeLocator } from "@/features/cases/locator";
import { useI18n } from "@/i18n/provider";
import { type AnalysisOut, type Locator, type Observation } from "@/lib/api/types";

/** One side of a conflict: what a piece of evidence says and exactly where it says it. */
export interface ConflictSide {
  text: string;
  source: string | null;
  locator: Locator | null;
  observationId: string | null;
}

export interface EvidenceConflict {
  id: string;
  statement: string;
  sides: ConflictSide[];
}

/** Analysis statuses that report disagreeing evidence (AnalysisOut.status is an additive, optional field). */
const CONFLICT_STATUSES = new Set(["CONFLICTING_EVIDENCE", "CONFLICT", "EVIDENCE_CONFLICT"]);

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function asLocator(value: unknown): Locator | null {
  const record = asRecord(value);
  return record && typeof record.artifact_id === "string" ? (record as unknown as Locator) : null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

/**
 * Collects the conflicts the analysis REPORTED (FT-06): observations with `fact_kind: CONFLICT`
 * and their sides (`data.sides | data.evidence | data.items`, or `data.observation_ids` pointing
 * at other observations). The UI never infers a conflict or a root cause on its own.
 */
export function findConflicts(observations: readonly Observation[]): EvidenceConflict[] {
  const byId = new Map(observations.map((o) => [o.id, o]));
  return observations
    .filter((o) => o.fact_kind === "CONFLICT")
    .map((o) => {
      const data = o.data ?? {};
      const raw = [data.sides, data.evidence, data.items].find(Array.isArray) as unknown[] | undefined;
      const sides: ConflictSide[] = [];
      for (const item of raw ?? []) {
        const record = asRecord(item);
        if (!record) {
          if (typeof item === "string") sides.push({ text: item, source: null, locator: null, observationId: null });
          continue;
        }
        const linked = str(record.observation_id) ? byId.get(record.observation_id as string) : undefined;
        sides.push({
          text: str(record.text) ?? str(record.text_sanitized) ?? str(record.statement) ?? linked?.text_sanitized ?? "",
          source: str(record.source) ?? str(record.kind) ?? str(record.label) ?? linked?.extractor ?? null,
          locator: asLocator(record.locator) ?? linked?.locator ?? null,
          observationId: str(record.observation_id),
        });
      }
      const ids = Array.isArray(data.observation_ids) ? data.observation_ids.filter((x): x is string => typeof x === "string") : [];
      for (const id of ids) {
        const linked = byId.get(id);
        if (!linked || sides.some((s) => s.observationId === id)) continue;
        sides.push({ text: linked.text_sanitized, source: linked.extractor ?? null, locator: linked.locator ?? null, observationId: id });
      }
      if (sides.length === 0 && o.locator) sides.push({ text: o.text_sanitized, source: o.extractor ?? null, locator: o.locator, observationId: o.id });
      return { id: o.id, statement: o.text_sanitized, sides };
    });
}

export function analysisReportsConflict(analysis: Pick<AnalysisOut, "observations"> & { status?: unknown }): boolean {
  return (typeof analysis.status === "string" && CONFLICT_STATUSES.has(analysis.status)) || findConflicts(analysis.observations ?? []).length > 0;
}

/**
 * Explicit conflict panel: every side with its evidence locator, and the statement that no root
 * cause is asserted until the conflict is resolved by more evidence or an experiment.
 */
export function EvidenceConflicts({ analysis }: { analysis: Pick<AnalysisOut, "observations"> & { status?: unknown } }) {
  const { t } = useI18n();
  const conflicts = findConflicts(analysis.observations ?? []);
  if (!analysisReportsConflict(analysis)) return null;
  return (
    <Notice tone="warn" title={t("conflict.title")}>
      <p>{t("conflict.noRootCause")}</p>
      {conflicts.length === 0 ? <p className="mt-1">{t("conflict.reportedWithoutDetail")}</p> : null}
      <ul className="mt-2 space-y-3">
        {conflicts.map((conflict) => (
          <li key={conflict.id}>
            <p className="font-medium">{conflict.statement}</p>
            {conflict.sides.length > 0 ? (
              <ol className="mt-1 list-decimal space-y-1 pl-5">
                {conflict.sides.map((side, index) => (
                  <li key={index}>
                    {side.source ? <span className="font-medium">{side.source}: </span> : null}
                    <span>{side.text || t("conflict.noText")}</span>
                    <span className="block text-xs">
                      {side.locator ? (
                        <>
                          {t("conflict.evidence")}: <ShortId value={side.locator.artifact_id} /> · {describeLocator(side.locator, t)}
                        </>
                      ) : (
                        t("conflict.noLocator")
                      )}
                    </span>
                  </li>
                ))}
              </ol>
            ) : null}
          </li>
        ))}
      </ul>
    </Notice>
  );
}
