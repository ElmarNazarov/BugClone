// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ArtifactDownloadButton } from "@/components/artifact-download";
import { ConfirmAction } from "@/components/confirm-action";
import { BlockedNotice, ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Badge,
  Button,
  CheckboxGroup,
  DataTable,
  EmptyState,
  EnumBadge,
  FilterBar,
  JsonView,
  KeyValues,
  LiveStatus,
  LoadMore,
  Loading,
  Mono,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { runHref } from "@/features/cases/case-runs";
import { FaultProfileEditor, faultTranslator } from "@/features/experiments/fault-editor";
import {
  MAX_VARIANTS,
  newFaultDraft,
  parseVariants,
  REVISION_REF_PATTERN,
  validateFaultDraft,
  variantProblem,
  type FaultDraft,
  type FaultErrors,
} from "@/features/experiments/fault-profile";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import {
  BROWSER_ENGINES,
  EXPERIMENT_KINDS,
  RUN_STATUSES,
  RUN_TERMINAL_STATUSES,
  VERDICTS,
  type BrowserEngine,
  type ExperimentCreate,
  type ExperimentKind,
  type ExperimentOut,
  type ExperimentVariantResult,
  type FaultProfile,
  type RunStatus,
} from "@/lib/api/types";
import { useInterval } from "@/lib/hooks/use-interval";
import { usePaged, useResource } from "@/lib/hooks/use-resource";

export function experimentHref(id: string): string {
  return `/experiments/${encodeURIComponent(id)}`;
}

/** Mirrors the API limits (`ExperimentCreate`, apps/api experiments service). */
export const MAX_ATTEMPTS = 100;
const POLL_MS = 3_000;
const LIST_POLL_MS = 10_000;

export interface ExperimentDraft {
  kind: ExperimentKind;
  attempts: string;
  seeds: string;
  browsers: BrowserEngine[];
  /** Typed fault profile (`fault_injection`). */
  fault: FaultDraft;
  /** Pinned baseline revision (`differential`, `version_variant`); empty = the case's revision. */
  baselineRef: string;
  /** Pinned revision to compare (`differential`). */
  variantRef: string;
  /** `<service>=<image>` arms, one per line (`version_variant`). */
  variants: string;
}

type DraftField = "attempts" | "seeds" | "browsers" | "baselineRef" | "variantRef" | "variants";
export type DraftErrors = Partial<Record<DraftField, string>> & { fault?: FaultErrors };

type Translate = ReturnType<typeof useI18n>["t"];

export function newExperimentDraft(): ExperimentDraft {
  return { kind: "flaky_repeat", attempts: "5", seeds: "", browsers: [], fault: newFaultDraft(), baselineRef: "", variantRef: "", variants: "" };
}

function checkRef(value: string, t: Translate): string | undefined {
  return value && !REVISION_REF_PATTERN.test(value) ? t("experiments.err.ref") : undefined;
}

/**
 * Client-side validation with the same rules the API enforces (it re-validates): attempts 1..100,
 * unique non-negative integer seeds (no more than attempts), ≥2 browsers only for cross_browser, a
 * typed fault profile only for fault_injection, pinned revisions for differential (the variant is
 * required here: without it the API would accept the experiment and end it BLOCKED), and 1..8 pinned
 * `<service>=<image>` arms only for version_variant.
 */
export function validateExperimentDraft(draft: ExperimentDraft, t: Translate): { body: Omit<ExperimentCreate, "idempotency_key"> | null; errors: DraftErrors } {
  const errors: DraftErrors = {};
  const attempts = Number(draft.attempts);
  if (!Number.isInteger(attempts) || attempts < 1 || attempts > MAX_ATTEMPTS) {
    errors.attempts = t("experiments.err.attempts", { max: MAX_ATTEMPTS });
  }
  const seedTokens = draft.seeds
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const seeds = seedTokens.map((s) => (/^\d+$/.test(s) ? Number(s) : Number.NaN));
  if (seeds.some((s) => !Number.isSafeInteger(s) || s < 0)) errors.seeds = t("experiments.err.seedsInvalid");
  else if (new Set(seeds).size !== seeds.length) errors.seeds = t("experiments.err.seedsUnique");
  else if (!errors.attempts && seeds.length > attempts) errors.seeds = t("experiments.err.seedsTooMany");

  if (draft.kind === "cross_browser" && draft.browsers.length < 2) errors.browsers = t("experiments.err.browsersCross");
  if (draft.kind !== "cross_browser" && draft.browsers.length > 1) errors.browsers = t("experiments.err.browsersSingle");

  let fault: FaultProfile | undefined;
  if (draft.kind === "fault_injection") {
    const checked = validateFaultDraft(draft.fault, faultTranslator(t));
    if (checked.profile) fault = checked.profile;
    else errors.fault = checked.errors;
  }

  const baselineRef = draft.baselineRef.trim();
  const variantRef = draft.variantRef.trim();
  const usesBaseline = draft.kind === "differential" || draft.kind === "version_variant";
  if (usesBaseline) {
    const problem = checkRef(baselineRef, t);
    if (problem) errors.baselineRef = problem;
  }
  if (draft.kind === "differential") {
    if (!variantRef) errors.variantRef = t("experiments.err.variantRefRequired");
    else errors.variantRef = checkRef(variantRef, t) ?? (variantRef === baselineRef ? t("experiments.err.refsEqual") : undefined);
    if (!errors.variantRef) delete errors.variantRef;
  }

  let variants: string[] = [];
  if (draft.kind === "version_variant") {
    variants = parseVariants(draft.variants);
    const invalid = variants.map((v) => [v, variantProblem(v)] as const).find(([, problem]) => problem !== null);
    if (variants.length === 0) errors.variants = t("experiments.err.variantsRequired");
    else if (variants.length > MAX_VARIANTS) errors.variants = t("experiments.err.variantsTooMany", { max: MAX_VARIANTS });
    else if (invalid) errors.variants = t(`experiments.err.variant.${invalid[1]}` as MessageKey, { value: invalid[0] });
    else if (new Set(variants).size !== variants.length) errors.variants = t("experiments.err.variantsUnique");
  }

  if (Object.keys(errors).length > 0) return { body: null, errors };
  return {
    body: {
      kind: draft.kind,
      attempts,
      ...(seeds.length > 0 ? { seeds } : {}),
      ...(draft.browsers.length > 0 ? { browsers: draft.browsers } : {}),
      ...(fault ? { fault } : {}),
      ...(usesBaseline && baselineRef ? { baseline_ref: baselineRef } : {}),
      ...(draft.kind === "differential" ? { variant_ref: variantRef } : {}),
      ...(variants.length > 0 ? { variants } : {}),
    },
    errors,
  };
}

export function StartExperiment({ caseId, onStarted }: { caseId: string; onStarted?: (experiment: ExperimentOut) => void }) {
  const { t, tEnum } = useI18n();
  const router = useRouter();
  const [draft, setDraft] = useState<ExperimentDraft>(newExperimentDraft);
  const [errors, setErrors] = useState<DraftErrors>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const update = (patch: Partial<ExperimentDraft>) => {
    keyRef.current = null; // a changed request is a new logical request
    setDraft((prev) => ({ ...prev, ...patch }));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const { body, errors: found } = validateExperimentDraft(draft, t);
    setErrors(found);
    if (!body) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const experiment = await api.createExperiment(caseId, { ...body, idempotency_key: keyRef.current });
      keyRef.current = null;
      onStarted?.(experiment);
      router.push(experimentHref(experiment.id));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const invalidCount = Object.keys(errors).filter((k) => k !== "fault").length + (errors.fault ? 1 : 0);
  return (
    <form onSubmit={submit} className="space-y-3" noValidate>
      <p className="text-sm text-muted">{t("experiments.help")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SelectField
          label={t("experiments.kind")}
          value={draft.kind}
          onChange={(e) => {
            const kind = e.target.value as ExperimentKind;
            update({ kind, browsers: kind === "cross_browser" && draft.browsers.length < 2 ? ["chromium", "firefox"] : draft.browsers });
          }}
          help={t(`experiments.kindHelp.${draft.kind}`)}
          options={EXPERIMENT_KINDS.map((k) => ({ value: k, label: tEnum("experimentKind", k) }))}
        />
        <TextField
          label={t("experiments.attempts")}
          type="number"
          inputMode="numeric"
          min={1}
          max={MAX_ATTEMPTS}
          required
          value={draft.attempts}
          error={errors.attempts}
          onChange={(e) => update({ attempts: e.target.value })}
        />
        <TextField
          label={t("experiments.seeds")}
          help={t("experiments.seedsHelp")}
          value={draft.seeds}
          error={errors.seeds}
          onChange={(e) => update({ seeds: e.target.value })}
        />
      </div>
      <div>
        <CheckboxGroup
          legend={draft.kind === "cross_browser" ? t("experiments.browsersCross") : t("experiments.browserOptional")}
          options={BROWSER_ENGINES.map((b) => ({ value: b, label: tEnum("browser", b) }))}
          value={draft.browsers}
          onChange={(browsers) => update({ browsers })}
        />
        {errors.browsers ? (
          <p className="mt-1 text-xs font-medium text-danger-fg" role="alert">
            {errors.browsers}
          </p>
        ) : null}
      </div>
      {draft.kind === "differential" || draft.kind === "version_variant" ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <TextField
            label={t("experiments.baselineRef")}
            help={t("experiments.baselineRefHelp")}
            autoComplete="off"
            spellCheck={false}
            value={draft.baselineRef}
            error={errors.baselineRef}
            onChange={(e) => update({ baselineRef: e.target.value })}
          />
          {draft.kind === "differential" ? (
            <TextField
              label={t("experiments.variantRef")}
              help={t("experiments.variantRefHelp")}
              required
              autoComplete="off"
              spellCheck={false}
              value={draft.variantRef}
              error={errors.variantRef}
              onChange={(e) => update({ variantRef: e.target.value })}
            />
          ) : null}
        </div>
      ) : null}
      {draft.kind === "version_variant" ? (
        <TextField
          label={t("experiments.variants")}
          help={t("experiments.variantsHelp", { max: MAX_VARIANTS })}
          multiline
          rows={3}
          required
          spellCheck={false}
          className="font-mono"
          value={draft.variants}
          error={errors.variants}
          onChange={(e) => update({ variants: e.target.value })}
        />
      ) : null}
      {draft.kind === "fault_injection" ? (
        <FaultProfileEditor draft={draft.fault} errors={errors.fault ?? { profile: {}, scenarios: {} }} onChange={(fault) => update({ fault })} />
      ) : null}
      <Button type="submit" variant="primary" busy={busy} disabled={busy}>
        {t("experiments.start")}
      </Button>
      <LiveStatus message={invalidCount > 0 ? t("experiments.invalid") : ""} />
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function isActive(status: RunStatus): boolean {
  return !RUN_TERMINAL_STATUSES.has(status);
}

/** Strict verdict (deterministic oracle over valid samples) — "PENDING" while attempts run. */
function StrictVerdict({ value }: { value: string | null | undefined }) {
  const { t } = useI18n();
  if (!value || value === "PENDING") return <Badge tone="neutral">{t("experiments.pending")}</Badge>;
  if (value === "NOT_EVALUATED") return <Badge tone="neutral">{t("experiments.notEvaluated")}</Badge>;
  if ((VERDICTS as readonly string[]).includes(value)) return <EnumBadge kind="verdict" value={value} />;
  return <Badge tone="neutral">{value}</Badge>;
}

/** Wilson interval of the matched-failure proportion, e.g. "40 % – 88 % (95 %)". */
export function formatInterval(
  interval: readonly [number, number] | null | undefined,
  level: unknown,
  formatNumber: ReturnType<typeof useI18n>["formatNumber"],
): string | null {
  if (!interval) return null;
  const pct = (n: number) => formatNumber(n, { style: "percent", maximumFractionDigits: 1 });
  const lvl = typeof level === "number" ? ` (${formatNumber(level, { style: "percent", maximumFractionDigits: 0 })})` : "";
  return `${pct(interval[0])} – ${pct(interval[1])}${lvl}`;
}

export function ExperimentsTable({ experiments, caption }: { experiments: ExperimentOut[]; caption: string }) {
  const { t, tEnum, formatDateTime, formatNumber } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={[
        t("common.id"),
        t("experiments.kind"),
        t("common.status"),
        t("experiments.strictVerdict"),
        t("experiments.matches"),
        t("experiments.interval"),
        t("common.created"),
      ]}
    >
      {experiments.map((experiment) => {
        const result = experiment.result;
        return (
          <tr key={experiment.id}>
            <Td>
              <AppLink href={experimentHref(experiment.id)}>
                <span className="sr-only">{t("experiments.open")}</span>{" "}
                <ShortId value={experiment.id} />
              </AppLink>
            </Td>
            <Td>{result ? tEnum("experimentKind", result.kind) : "—"}</Td>
            <Td>
              <EnumBadge kind="runStatus" value={experiment.status} />
            </Td>
            <Td>
              <StrictVerdict value={result?.strict_verdict} />
            </Td>
            <Td className="tabular-nums">
              {result ? t("experiments.matchesOf", { matched: result.match_count ?? 0, samples: result.sample_count ?? 0 }) : "—"}
            </Td>
            <Td className="whitespace-nowrap tabular-nums">
              {formatInterval(result?.confidence_interval, result?.parameters?.confidence_level, formatNumber) ?? "—"}
            </Td>
            <Td className="whitespace-nowrap text-muted">{formatDateTime(experiment.created_at)}</Td>
          </tr>
        );
      })}
    </DataTable>
  );
}

/** Case tab: start an experiment and list the case's experiments (FP-14, FP-15). */
export function CaseExperiments({ caseId, canRun }: { caseId: string; canRun: boolean }) {
  const { t, tEnum } = useI18n();
  const [status, setStatus] = useState<RunStatus | "">("");
  const list = usePaged(`experiments:${caseId}:${status}`, (cursor, signal) => api.listExperiments(caseId, { cursor, signal, status }));
  const active = list.items.some((e) => isActive(e.status));
  useInterval(list.reload, active && !list.loading && !list.hasMore ? LIST_POLL_MS : null);
  return (
    <div className="space-y-4">
      {canRun ? (
        <Panel title={t("experiments.start")}>
          <StartExperiment caseId={caseId} />
        </Panel>
      ) : null}
      <Panel title={t("experiments.title")} actions={<Button variant="ghost" onClick={list.reload}>{t("common.refresh")}</Button>}>
        <div className="space-y-3">
          <FilterBar legend={t("experiments.filters")} columns={2}>
            <SelectField
              label={t("experiments.filter.status")}
              value={status}
              onChange={(e) => setStatus(e.target.value as RunStatus | "")}
              options={[{ value: "", label: t("common.all") }, ...RUN_STATUSES.map((s) => ({ value: s, label: tEnum("runStatus", s) }))]}
            />
          </FilterBar>
          {list.error ? <ErrorView error={list.error} onRetry={list.reload} /> : null}
          {list.loading && list.items.length === 0 ? <Loading /> : null}
          {!list.loading && !list.error && list.items.length === 0 ? <EmptyState>{t("experiments.empty")}</EmptyState> : null}
          {list.items.length > 0 ? <ExperimentsTable experiments={list.items} caption={t("experiments.title")} /> : null}
          <LoadMore hasMore={list.hasMore} loading={list.loading} onClick={list.loadMore} />
        </div>
      </Panel>
    </div>
  );
}

function AttemptsTable({ experiment }: { experiment: ExperimentOut }) {
  const { t, formatDuration } = useI18n();
  const attempts = experiment.result?.attempts ?? [];
  if (attempts.length === 0) return <EmptyState>{t("experiments.noAttempts")}</EmptyState>;
  return (
    <DataTable
      caption={t("experiments.attemptsTitle")}
      captionHidden
      headers={[t("experiments.attempt"), t("experiments.outcome"), t("experiments.duration"), t("experiments.seed"), t("experiments.parameters"), t("experiments.evidence")]}
    >
      {[...attempts]
        .sort((a, b) => a.attempt - b.attempt)
        .map((attempt) => (
          <tr key={attempt.attempt}>
            <Td className="tabular-nums">{attempt.attempt}</Td>
            <Td>
              <EnumBadge kind="outcome" value={attempt.outcome} />
            </Td>
            <Td className="whitespace-nowrap tabular-nums">{formatDuration(attempt.duration_ms)}</Td>
            <Td className="tabular-nums">{attempt.seed ?? "—"}</Td>
            <Td>
              {attempt.parameters && Object.keys(attempt.parameters).length > 0 ? (
                <JsonView value={attempt.parameters} label={t("experiments.parameters")} />
              ) : (
                "—"
              )}
            </Td>
            <Td className="text-xs">
              {(attempt.evidence_refs ?? []).length > 0
                ? (attempt.evidence_refs ?? []).map((ref) => (
                    <Mono key={ref} className="mr-1 break-all">
                      {ref}
                    </Mono>
                  ))
                : "—"}
            </Td>
          </tr>
        ))}
    </DataTable>
  );
}

/**
 * Per-arm results of a comparative experiment (FP-07, BD-13): each browser, revision or variant arm
 * has its own strict verdict from the verification gate and its own counts; arms are never pooled.
 */
export function ArmsTable({ arms, confidenceLevel }: { arms: ExperimentVariantResult[]; confidenceLevel: unknown }) {
  const { t, tEnum, formatNumber } = useI18n();
  return (
    <DataTable
      caption={t("experiments.armsTitle")}
      captionHidden
      headers={[
        t("experiments.arm"),
        t("experiments.armKind"),
        t("experiments.strictVerdict"),
        t("experiments.matches"),
        t("experiments.interval"),
        t("experiments.negativeControl"),
        t("experiments.runs"),
      ]}
    >
      {arms.map((arm) => (
        <tr key={`${arm.kind ?? "baseline"}:${arm.name}`}>
          <Td>
            <span className="font-medium">{arm.kind === "browser" ? tEnum("browser", arm.name) : arm.name}</span>
            {arm.ref ? <Mono className="block break-all text-xs text-muted">{arm.ref}</Mono> : null}
            {arm.profile_fingerprint ? (
              <span className="block text-xs text-muted">
                {t("experiments.fingerprint")}: <ShortId value={arm.profile_fingerprint} length={19} />
              </span>
            ) : null}
            {(arm.blocked_reasons ?? []).length > 0 ? (
              <ul className="mt-1 list-disc pl-4 text-xs text-warn-fg">
                {(arm.blocked_reasons ?? []).map((reason, index) => (
                  <li key={index}>{reason}</li>
                ))}
              </ul>
            ) : null}
          </Td>
          <Td>{tEnum("armKind", arm.kind ?? "baseline")}</Td>
          <Td>
            <StrictVerdict value={arm.strict_verdict} />
          </Td>
          <Td className="tabular-nums">{t("experiments.matchesOf", { matched: arm.match_count ?? 0, samples: arm.sample_count ?? 0 })}</Td>
          <Td className="whitespace-nowrap tabular-nums">{formatInterval(arm.confidence_interval, confidenceLevel, formatNumber) ?? "—"}</Td>
          <Td>
            <EnumBadge kind="negativeControl" value={arm.negative_control ?? "NOT_RUN"} />
          </Td>
          <Td>
            {(arm.run_ids ?? []).length > 0 ? (
              <ul className="flex flex-wrap gap-1">
                {(arm.run_ids ?? []).map((id) => (
                  <li key={id}>
                    <AppLink href={runHref(id)}>
                      <ShortId value={id} />
                    </AppLink>
                  </li>
                ))}
              </ul>
            ) : (
              "—"
            )}
          </Td>
        </tr>
      ))}
    </DataTable>
  );
}

function OutcomeCounts({ counts }: { counts: unknown }) {
  const { tEnum } = useI18n();
  if (!counts || typeof counts !== "object") return null;
  const entries = Object.entries(counts as Record<string, unknown>).filter((e): e is [string, number] => typeof e[1] === "number");
  if (entries.length === 0) return null;
  return (
    <ul className="flex flex-wrap gap-2">
      {entries.map(([outcome, count]) => (
        <li key={outcome}>
          <Badge tone="neutral">
            {tEnum("outcome", outcome)}: {count}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

/** `/experiments/{id}`: live status, strict verdict, counts and uncertainty, per-attempt outcomes (FT-11). */
export function ExperimentDetail({ experimentId }: { experimentId: string }) {
  const { t, tEnum, formatDateTime, formatNumber } = useI18n();
  const res = useResource(`experiment:${experimentId}`, (signal) => api.getExperiment(experimentId, { signal }));
  const experiment = res.data;
  const caseRes = useResource(experiment ? `case:${experiment.case_id}` : null, (signal) => api.getCase(experiment?.case_id as string, { signal }));
  const projectId = caseRes.data?.project_id ?? null;
  const projectRes = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  const active = experiment ? isActive(experiment.status) : false;
  useInterval(res.reload, active && !res.loading ? POLL_MS : null);

  const [announcement, setAnnouncement] = useState("");
  const lastStatus = useRef<string | null>(null);
  useEffect(() => {
    if (!experiment) return;
    if (lastStatus.current !== null && lastStatus.current !== experiment.status) {
      setAnnouncement(t("experiments.statusChanged", { status: tEnum("runStatus", experiment.status) }));
    }
    lastStatus.current = experiment.status;
  }, [experiment, t, tEnum]);

  if (res.loading && !experiment) return <Loading />;
  if (!experiment) return <ErrorView error={res.error} onRetry={res.reload} />;
  const result = experiment.result;
  const interval = formatInterval(result?.confidence_interval, result?.parameters?.confidence_level, formatNumber);
  const strict = result?.strict_verdict;

  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={projectRes.data}
        items={[
          ...(caseRes.data ? [{ href: `/cases/${encodeURIComponent(caseRes.data.id)}`, label: caseRes.data.title }] : []),
          { label: t("experiments.detailTitle") },
        ]}
      />
      <PageHeader
        title={`${t("experiments.detailTitle")} ${experiment.id}`}
        subtitle={result ? tEnum("experimentKind", result.kind) : undefined}
        actions={
          <Button variant="ghost" onClick={res.reload}>
            {t("common.refresh")}
          </Button>
        }
      />
      <LiveStatus message={announcement} />
      {res.error ? <ErrorView error={res.error} onRetry={res.reload} /> : null}
      <Panel title={t("experiments.summary")}>
        <KeyValues
          items={[
            [t("common.status"), <EnumBadge key="s" kind="runStatus" value={experiment.status} />],
            [t("experiments.strictVerdict"), <StrictVerdict key="v" value={strict} />],
            [
              t("experiments.matches"),
              result ? t("experiments.matchesOf", { matched: result.match_count ?? 0, samples: result.sample_count ?? 0 }) : "—",
            ],
            [t("experiments.interval"), interval ?? t("experiments.noInterval")],
            result?.parameters?.interval_method ? [t("experiments.intervalMethod"), String(result.parameters.interval_method)] : null,
            [t("experiments.outcomeCounts"), <OutcomeCounts key="o" counts={result?.parameters?.outcome_counts} />],
            result ? [t("experiments.fingerprint"), <Mono key="f" className="break-all">{result.profile_fingerprint}</Mono>] : null,
            [t("approval.case"), <AppLink key="c" href={`/cases/${encodeURIComponent(experiment.case_id)}`}><ShortId value={experiment.case_id} /></AppLink>],
            [t("common.created"), formatDateTime(experiment.created_at)],
          ]}
        />
        <p className="mt-3 text-xs text-muted">{t("experiments.verdictNote")}</p>
      </Panel>
      {strict === "FLAKY" ? <Notice tone="warn">{t("experiments.flakyNote")}</Notice> : null}
      {(result?.blocked_reasons ?? []).map((reason, index) => (
        <BlockedNotice key={index} title={t("experiments.blockedTitle")} reason={reason} remediation={t("experiments.blockedRemediation")} />
      ))}
      {active ? (
        <Panel title={t("experiments.control")}>
          <ConfirmAction
            label={t("experiments.cancel")}
            confirmText={t("experiments.cancelConfirm")}
            confirmLabel={t("experiments.cancelConfirmButton")}
            doneText={t("experiments.cancelRequested")}
            disabled={experiment.status === "CANCELLING"}
            onConfirm={async () => res.setData(await api.cancelExperiment(experiment.id))}
          />
        </Panel>
      ) : null}
      {(result?.variants ?? []).length > 0 ? (
        <Panel title={t("experiments.armsTitle")}>
          <p className="mb-3 text-xs text-muted">{t("experiments.armsNote")}</p>
          <ArmsTable arms={result?.variants ?? []} confidenceLevel={result?.parameters?.confidence_level} />
        </Panel>
      ) : null}
      {result?.fault_events_artifact_id ? (
        <Panel title={t("experiments.faultEvents")}>
          <p className="mb-3 text-xs text-muted">{t("experiments.faultEventsHelp")}</p>
          <ArtifactDownloadButton
            artifactId={result.fault_events_artifact_id}
            fileName={`fault-events-${experiment.id}.json`}
            label={t("experiments.faultEventsDownload")}
          />
        </Panel>
      ) : null}
      <Panel title={t("experiments.attemptsTitle")}>
        <AttemptsTable experiment={experiment} />
      </Panel>
      {(result?.run_ids ?? []).length > 0 ? (
        <Panel title={t("experiments.runs")}>
          <ul className="flex flex-wrap gap-2">
            {(result?.run_ids ?? []).map((id) => (
              <li key={id}>
                <AppLink href={runHref(id)}>
                  <ShortId value={id} />
                </AppLink>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      {result?.cost && Object.keys(result.cost).length > 0 ? (
        <Panel title={t("experiments.cost")}>
          <JsonView value={result.cost} label={t("experiments.cost")} />
        </Panel>
      ) : null}
    </div>
  );
}
