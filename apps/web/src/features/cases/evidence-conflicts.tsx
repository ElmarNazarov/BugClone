// SPDX-License-Identifier: Apache-2.0
"use client";

import { useId, useRef, useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EnumBadge, KeyValues, Mono, Notice, ShortId, Td, TextField } from "@/components/ui";
import { EvidenceRef } from "@/features/cases/evidence-ref";
import { describeLocator } from "@/features/cases/locator";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import {
  type AnalysisOut,
  type ConflictResolutionOut,
  type ConflictSide as TypedConflictSide,
  type EvidenceConflict as TypedConflict,
  type Locator,
  type Observation,
} from "@/lib/api/types";

export const MAX_RESOLUTION_NOTE = 2000;

export type Modality = TypedConflictSide["modality"];
export type Trusted = ConflictResolutionOut["trusted"];
export type ConfidenceImpact = NonNullable<TypedConflict["confidence_impact"]>;
export const MODALITIES: readonly Modality[] = ["visual", "machine", "reported"];
export const CONFLICT_KINDS: readonly TypedConflict["kind"][] = ["status_mismatch", "failure_not_captured", "no_error_logged", "value_mismatch"];
export const CONFIDENCE_IMPACTS: readonly ConfidenceImpact[] = ["none", "contested_evidence", "all_hypotheses"];
export const CHECK_OUTCOMES = ["violated", "holds", "unknown"] as const;

type AnalysisLike = Pick<AnalysisOut, "observations"> & { conflicts?: TypedConflict[]; status?: unknown };

// ------------------------------------------------------------------------------------------ typed conflicts (0.11)

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function isTypedConflict(value: unknown): value is TypedConflict {
  const r = asRecord(value);
  return (
    !!r &&
    typeof r.id === "string" &&
    typeof r.fingerprint === "string" &&
    typeof r.summary === "string" &&
    typeof r.subject === "string" &&
    (r.severity === "strong" || r.severity === "weak") &&
    typeof r.kind === "string" &&
    (r.sides === undefined || Array.isArray(r.sides))
  );
}

/**
 * The conflicts the analysis reported, typed (contracts 0.11): `AnalysisOut.conflicts`, or, from an
 * API that only stores them in `CONFLICT` observations, their `data.conflict`. Never inferred here.
 */
export function typedConflicts(analysis: AnalysisLike): TypedConflict[] {
  if ((analysis.conflicts ?? []).length > 0) return analysis.conflicts ?? [];
  const seen = new Set<string>();
  const found: TypedConflict[] = [];
  for (const o of analysis.observations ?? []) {
    if (o.fact_kind !== "CONFLICT") continue;
    const candidate = o.data?.conflict;
    if (isTypedConflict(candidate) && !seen.has(candidate.id)) {
      seen.add(candidate.id);
      found.push(candidate);
    }
  }
  return found;
}

/** `confidence_impact`, or the producer's derivation: resolved → none, strong → all, weak → contested. */
export function confidenceImpact(conflict: TypedConflict): ConfidenceImpact {
  if (conflict.confidence_impact) return conflict.confidence_impact;
  if (conflict.resolved) return "none";
  return conflict.severity === "strong" ? "all_hypotheses" : "contested_evidence";
}

// ------------------------------------------------------------------------------------------ legacy CONFLICT observations

/** One side of a conflict from an observation without a typed `data.conflict` (pre-0.11 producers). */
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

/** Analysis statuses that report disagreeing evidence (legacy producers). */
const CONFLICT_STATUSES = new Set(["CONFLICTING_EVIDENCE", "CONFLICT", "EVIDENCE_CONFLICT"]);

function asLocator(value: unknown): Locator | null {
  const record = asRecord(value);
  return record && typeof record.artifact_id === "string" ? (record as unknown as Locator) : null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

/**
 * Collects the conflicts the analysis REPORTED (FT-06) in `CONFLICT` observations without a typed
 * `data.conflict`: their sides (`data.sides | data.evidence | data.items`, or `data.observation_ids`).
 */
export function findConflicts(observations: readonly Observation[]): EvidenceConflict[] {
  const byId = new Map(observations.map((o) => [o.id, o]));
  return observations
    .filter((o) => o.fact_kind === "CONFLICT" && !isTypedConflict(o.data?.conflict))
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
          text: str(record.text) ?? str(record.text_sanitized) ?? str(record.statement) ?? str(record.claim) ?? linked?.text_sanitized ?? "",
          source: str(record.source) ?? str(record.modality) ?? str(record.kind) ?? str(record.label) ?? linked?.extractor ?? null,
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

/** True while an unresolved conflict stands: hypotheses are then not a root cause (FT-06). */
export function analysisReportsConflict(analysis: AnalysisLike): boolean {
  const typed = typedConflicts(analysis);
  if (typed.some((c) => !c.resolved)) return true;
  return (typeof analysis.status === "string" && CONFLICT_STATUSES.has(analysis.status)) || findConflicts(analysis.observations ?? []).length > 0;
}

// ------------------------------------------------------------------------------------------ UI

function numbers(values: readonly number[] | undefined, formatNumber: ReturnType<typeof useI18n>["formatNumber"]): string {
  return (values ?? []).map((v) => formatNumber(v, { maximumFractionDigits: 4 })).join(", ");
}

const SEVERITY_TONE = { strong: "danger", weak: "warn" } as const;
const IMPACT_TONE = { none: "neutral", contested_evidence: "warn", all_hypotheses: "danger" } as const;
const OUTCOME_TONE = { violated: "danger", holds: "ok", unknown: "neutral" } as const;

function SidesTable({ conflict }: { conflict: TypedConflict }) {
  const { t, tEnum, formatNumber } = useI18n();
  const sides = conflict.sides ?? [];
  if (sides.length === 0) return <p className="text-sm">{t("conflict.reportedWithoutDetail")}</p>;
  return (
    <DataTable
      caption={t("conflict.sidesCaption", { subject: conflict.subject })}
      captionHidden
      headers={[t("conflict.col.source"), t("conflict.col.claim"), t("conflict.col.values"), t("analysis.col.confidence"), t("conflict.evidence")]}
    >
      {sides.map((side) => (
        <tr key={side.observation_id}>
          <Td>
            <span className="font-medium">{tEnum("modality", side.modality)}</span>
            {side.extractor ? <span className="block text-xs text-muted">{side.extractor}</span> : null}
          </Td>
          <Td className="max-w-md">
            <span>{side.claim || t("conflict.noText")}</span>
            {side.excerpt ? <q className="mt-1 block text-xs text-muted">{side.excerpt}</q> : null}
          </Td>
          <Td className="text-xs tabular-nums">
            {(side.statuses ?? []).length > 0 ? <span className="block">{t("conflict.statuses", { values: (side.statuses ?? []).join(", ") })}</span> : null}
            {(side.values ?? []).length > 0 ? <span className="block">{t("conflict.values", { values: numbers(side.values, formatNumber) })}</span> : null}
            {(side.statuses ?? []).length === 0 && (side.values ?? []).length === 0 ? "—" : null}
          </Td>
          <Td>
            <EnumBadge kind="confidence" value={side.confidence} />
          </Td>
          <Td>
            <EvidenceRef artifactId={side.source_artifact_id ?? side.locator?.artifact_id} locator={side.locator} />
          </Td>
        </tr>
      ))}
    </DataTable>
  );
}

function DiffView({ conflict }: { conflict: TypedConflict }) {
  const { t, tEnum, formatNumber } = useI18n();
  const diff = conflict.diff;
  if (!diff) return null;
  const checks = (diff.sides ?? []).filter((s) => (s.checks ?? []).length > 0 || (s.statuses ?? []).length > 0 || Object.keys(s.values ?? {}).length > 0);
  const differences = diff.differences ?? [];
  const visual = diff.visual_differences ?? [];
  if (!diff.expected && checks.length === 0 && differences.length === 0 && visual.length === 0 && (diff.comparisons ?? []).length === 0) return null;
  return (
    <div className="space-y-2">
      <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">{t("conflict.diffTitle")}</h4>
      <KeyValues
        items={[
          diff.expected ? [t("conflict.expected"), diff.expected] : null,
          (diff.comparisons ?? []).length > 0 ? [t("conflict.comparisons"), <Mono key="c" className="text-xs">{(diff.comparisons ?? []).join(" · ")}</Mono>] : null,
          Object.keys(diff.reference_values ?? {}).length > 0
            ? [
                t("conflict.referenceValues"),
                Object.entries(diff.reference_values ?? {})
                  .map(([field, values]) => `${field} = ${numbers(values, formatNumber)}`)
                  .join("; "),
              ]
            : null,
        ]}
      />
      {checks.length > 0 ? (
        <DataTable caption={t("conflict.checksCaption")} captionHidden headers={[t("conflict.col.source"), t("conflict.col.check"), t("conflict.col.outcome"), t("conflict.col.values")]}>
          {checks.flatMap((side) =>
            (side.checks ?? []).length > 0
              ? (side.checks ?? []).map((check, index) => (
                  <tr key={`${side.modality}:${index}`}>
                    <Td>{tEnum("modality", side.modality)}</Td>
                    <Td>
                      <Mono className="text-xs">{check.comparison}</Mono>
                      {check.detail ? <span className="block text-xs text-muted">{check.detail}</span> : null}
                    </Td>
                    <Td>
                      <Badge tone={OUTCOME_TONE[check.outcome]}>{tEnum("checkOutcome", check.outcome)}</Badge>
                    </Td>
                    <Td className="text-xs tabular-nums">
                      {(side.statuses ?? []).length > 0 ? t("conflict.statuses", { values: (side.statuses ?? []).join(", ") }) : null}{" "}
                      {Object.entries(side.values ?? {})
                        .map(([field, values]) => `${field} = ${numbers(values, formatNumber)}`)
                        .join("; ")}
                    </Td>
                  </tr>
                ))
              : [
                  <tr key={side.modality}>
                    <Td>{tEnum("modality", side.modality)}</Td>
                    <Td>—</Td>
                    <Td>—</Td>
                    <Td className="text-xs tabular-nums">
                      {(side.statuses ?? []).length > 0 ? t("conflict.statuses", { values: (side.statuses ?? []).join(", ") }) : null}{" "}
                      {Object.entries(side.values ?? {})
                        .map(([field, values]) => `${field} = ${numbers(values, formatNumber)}`)
                        .join("; ")}
                    </Td>
                  </tr>,
                ],
          )}
        </DataTable>
      ) : null}
      {differences.length > 0 ? (
        <DataTable caption={t("conflict.differencesCaption")} captionHidden headers={[t("conflict.col.field"), t("conflict.col.left"), t("conflict.col.right"), t("conflict.col.delta")]}>
          {differences.map((d, index) => (
            <tr key={`${d.field}:${index}`}>
              <Td>
                <Mono className="text-xs">{d.field}</Mono>
              </Td>
              <Td className="tabular-nums">
                {tEnum("modality", d.left)}: {numbers(d.left_values, formatNumber) || "—"}
              </Td>
              <Td className="tabular-nums">
                {tEnum("modality", d.right)}: {numbers(d.right_values, formatNumber) || "—"}
              </Td>
              <Td className="tabular-nums">{typeof d.delta === "number" ? formatNumber(d.delta, { maximumFractionDigits: 4 }) : "—"}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      {visual.length > 0 ? (
        <DataTable caption={t("conflict.visualCaption")} captionHidden headers={[t("conflict.col.observation"), t("conflict.col.diffRatio"), t("conflict.evidence")]}>
          {visual.map((v) => (
            <tr key={v.observation_id}>
              <Td>
                <ShortId value={v.observation_id} />
                {(v.text_differences ?? []).length > 0 ? (
                  <span className="block text-xs text-muted">{t("conflict.textDifferences", { count: (v.text_differences ?? []).length })}</span>
                ) : null}
              </Td>
              <Td className="tabular-nums">{typeof v.diff_ratio === "number" ? formatNumber(v.diff_ratio, { style: "percent", maximumFractionDigits: 2 }) : "—"}</Td>
              <Td>
                <EvidenceRef artifactId={v.source_artifact_id ?? v.locator?.artifact_id} locator={v.locator} />
                {v.expected_artifact_id ? (
                  <span className="mt-1 block text-xs">
                    {t("conflict.expectedArtifact")}: <ShortId value={v.expected_artifact_id} />
                  </span>
                ) : null}
              </Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
    </div>
  );
}

/** Trust options: the modalities on the conflict's sides plus `both` (the discrepancy is the defect). */
export function trustOptions(conflict: TypedConflict): Trusted[] {
  const present = MODALITIES.filter((m) => (conflict.sides ?? []).some((s) => s.modality === m));
  return [...(present.length > 0 ? present : MODALITIES), "both"];
}

/**
 * Human resolution of one conflict (`POST /cases/{id}/conflicts/{conflict_id}/resolution`): which
 * evidence to trust and why. It is recorded as a REPORTED observation and never sets a verdict.
 * Keyboard: native radio group and textarea; the idempotency key survives a retry of the same input.
 */
export function ResolveConflictForm({ caseId, conflict, onResolved }: { caseId: string; conflict: TypedConflict; onResolved: (resolution: ConflictResolutionOut) => void }) {
  const { t, tEnum } = useI18n();
  const name = useId();
  const options = trustOptions(conflict);
  const [trusted, setTrusted] = useState<Trusted | "">("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [missing, setMissing] = useState(false);
  const keyRef = useRef<string | null>(null);
  const tooLong = note.length > MAX_RESOLUTION_NOTE;
  const errorId = `${name}-error`;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!trusted) {
      setMissing(true);
      return;
    }
    if (tooLong) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const resolution = await api.resolveConflict(caseId, conflict.id, { trusted, note: note.trim(), idempotency_key: keyRef.current });
      keyRef.current = null;
      onResolved(resolution);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-3 rounded-md border border-line p-3">
      <fieldset aria-describedby={missing ? errorId : undefined}>
        <legend className="mb-1 text-sm font-medium">{t("conflict.trustLegend")}</legend>
        <div className="space-y-1">
          {options.map((option) => (
            <label key={option} className="flex items-start gap-2 text-sm">
              <input
                type="radio"
                name={name}
                value={option}
                checked={trusted === option}
                onChange={() => {
                  keyRef.current = null;
                  setMissing(false);
                  setTrusted(option);
                }}
                className="mt-1"
              />
              <span>
                <span className="font-medium">{tEnum("trusted", option)}</span>
                <span className="block text-xs text-muted">{t(`conflict.trustHelp.${option}` as MessageKey)}</span>
              </span>
            </label>
          ))}
        </div>
        {missing ? (
          <p id={errorId} className="mt-1 text-xs font-medium text-danger-fg" role="alert">
            {t("conflict.trustRequired")}
          </p>
        ) : null}
      </fieldset>
      <TextField
        label={t("conflict.note")}
        help={t("conflict.noteHelp", { max: MAX_RESOLUTION_NOTE })}
        multiline
        rows={3}
        value={note}
        error={tooLong ? t("conflict.noteTooLong", { max: MAX_RESOLUTION_NOTE }) : undefined}
        onChange={(e) => {
          keyRef.current = null;
          setNote(e.target.value);
        }}
      />
      <Button type="submit" variant="primary" busy={busy} disabled={busy || tooLong}>
        {busy ? t("conflict.resolving") : t("conflict.resolve")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function ResolutionView({ trusted, note, author, createdAt }: { trusted?: Trusted | null; note?: string; author?: string | null; createdAt?: string | null }) {
  const { t, tEnum, formatDateTime } = useI18n();
  return (
    <KeyValues
      items={[
        [t("conflict.trusted"), trusted ? tEnum("trusted", trusted) : "—"],
        note ? [t("conflict.note"), note] : null,
        author ? [t("conflict.author"), <Mono key="a" className="text-xs">{author}</Mono>] : null,
        createdAt ? [t("common.created"), formatDateTime(createdAt)] : null,
      ]}
    />
  );
}

function ConflictCard({ caseId, conflict, canResolve, onResolved }: { caseId: string | null; conflict: TypedConflict; canResolve: boolean; onResolved?: () => void }) {
  const { t, tEnum } = useI18n();
  const headingId = useId();
  const [recorded, setRecorded] = useState<ConflictResolutionOut | null>(null);
  const impact = confidenceImpact(conflict);
  const resolved = conflict.resolved || !!recorded;
  return (
    <article aria-labelledby={headingId} className="space-y-3 rounded-md border border-line bg-surface p-3">
      <header className="space-y-1">
        <h3 id={headingId} className="font-medium">
          {conflict.summary}
        </h3>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Badge tone={SEVERITY_TONE[conflict.severity]}>{tEnum("conflictSeverity", conflict.severity)}</Badge>
          <Badge tone="neutral">{tEnum("conflictKind", conflict.kind)}</Badge>
          <Badge tone={IMPACT_TONE[impact]}>{tEnum("confidenceImpact", impact)}</Badge>
          {conflict.blocking && !resolved ? <Badge tone="danger">{t("conflict.blocking")}</Badge> : null}
          {resolved ? <Badge tone="ok">{t("conflict.resolved")}</Badge> : null}
          <span className="text-muted">
            {t("conflict.subject")}: <Mono className="text-xs">{conflict.subject}</Mono>
          </span>
        </div>
      </header>
      {!resolved && conflict.question ? (
        <p className="text-sm">
          <span className="font-medium">{t("conflict.question")}: </span>
          {conflict.question}
        </p>
      ) : null}
      <SidesTable conflict={conflict} />
      <DiffView conflict={conflict} />
      {conflict.resolution && conflict.resolved ? (
        <div>
          <h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("conflict.resolutionTitle")}</h4>
          <ResolutionView trusted={conflict.resolution.trusted} note={conflict.resolution.note} author={conflict.resolution.author} createdAt={conflict.resolution.created_at} />
        </div>
      ) : null}
      {recorded && !conflict.resolved ? (
        <Notice tone="ok" live title={t("conflict.recorded")}>
          <p>{t("conflict.recordedHelp")}</p>
          <ResolutionView trusted={recorded.trusted} note={recorded.note} author={recorded.author} createdAt={recorded.created_at} />
        </Notice>
      ) : null}
      {!resolved && canResolve && caseId ? (
        <ResolveConflictForm
          caseId={caseId}
          conflict={conflict}
          onResolved={(resolution) => {
            setRecorded(resolution);
            onResolved?.();
          }}
        />
      ) : null}
    </article>
  );
}

function LegacyConflicts({ conflicts }: { conflicts: EvidenceConflict[] }) {
  const { t } = useI18n();
  return (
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
  );
}

/**
 * Evidence conflicts (FT-06): every side with its modality, claim, values and exact evidence; the
 * expected/actual diff; how confidence is lowered; and, for a member with case:write, the resolution
 * form. No root cause is asserted while an unresolved conflict stands.
 */
export function EvidenceConflicts({
  analysis,
  caseId = null,
  canResolve = false,
  onResolved,
}: {
  analysis: AnalysisLike;
  caseId?: string | null;
  canResolve?: boolean;
  onResolved?: () => void;
}) {
  const { t } = useI18n();
  const typed = typedConflicts(analysis);
  const legacy = findConflicts(analysis.observations ?? []);
  const legacyStatus = typeof analysis.status === "string" && CONFLICT_STATUSES.has(analysis.status);
  if (typed.length === 0 && legacy.length === 0 && !legacyStatus) return null;
  const open = typed.filter((c) => !c.resolved).length + legacy.length;
  return (
    <section aria-label={t("conflict.title")} className="space-y-3">
      {open > 0 || legacyStatus ? (
        <Notice tone="warn" title={t("conflict.title")}>
          <p>{t("conflict.noRootCause")}</p>
          {typed.some((c) => !c.resolved && c.blocking) ? <p className="mt-1 font-medium">{t("conflict.blockingHelp")}</p> : null}
          {typed.length === 0 && legacy.length === 0 ? <p className="mt-1">{t("conflict.reportedWithoutDetail")}</p> : null}
          {legacy.length > 0 ? <LegacyConflicts conflicts={legacy} /> : null}
        </Notice>
      ) : (
        <Notice tone="neutral" title={t("conflict.allResolved")}>
          {t("conflict.allResolvedHelp")}
        </Notice>
      )}
      {typed.map((conflict) => (
        <ConflictCard key={conflict.id} caseId={caseId} conflict={conflict} canResolve={canResolve} onResolved={onResolved} />
      ))}
    </section>
  );
}
