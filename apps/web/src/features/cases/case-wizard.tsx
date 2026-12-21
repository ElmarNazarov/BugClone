// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  CheckboxField,
  EmptyState,
  KeyValues,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  TextField,
  cx,
} from "@/components/ui";
import { ArtifactTable, ArtifactUploader } from "@/features/artifacts/artifact-upload";
import { rememberArtifactId } from "@/features/artifacts/artifacts-view";
import { caseHref } from "@/features/cases/case-list";
import { useProject } from "@/features/projects/project-context";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import {
  type ArtifactOut,
  type Budgets,
  type CaseCategory,
  type CaseCreate,
  type DataMode,
  type PredicateText,
  type RunProfile,
  type SourceOut,
} from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

const STEPS = ["describe", "expectation", "environment", "evidence", "review"] as const;
type Step = (typeof STEPS)[number];
const CATEGORIES: CaseCategory[] = ["ui_api_data", "ui", "api", "data", "visual", "event", "native"];
const DATA_MODES: DataMode[] = ["synthetic_only", "approved_reference_reduction"];
const PREDICATE_KINDS: Array<PredicateText["kind"] & string> = ["predicate", "text", "value"];

interface Draft {
  title: string;
  description: string;
  category: CaseCategory;
  expectedKind: "predicate" | "text" | "value";
  expected: string;
  observedKind: "predicate" | "text" | "value";
  observed: string;
  sourceId: string;
  profile: RunProfile;
  dataMode: DataMode;
  budgets: Required<Pick<Budgets, "wall_seconds" | "max_candidates" | "max_llm_calls" | "max_tokens">>;
  external: boolean;
}

function predicate(kind: Draft["expectedKind"], text: string): PredicateText | null {
  const trimmed = text.trim();
  return trimmed ? { kind, text: trimmed } : null;
}

export function buildCaseCreate(draft: Draft, idempotencyKey: string): CaseCreate {
  return {
    title: draft.title.trim(),
    description: draft.description.trim() || null,
    category: draft.category,
    expected: predicate(draft.expectedKind, draft.expected),
    observed: predicate(draft.observedKind, draft.observed),
    source_id: draft.sourceId || null,
    run_profile: draft.profile,
    data_mode: draft.dataMode,
    budgets: { ...draft.budgets },
    external_provider_allowed: draft.external,
    idempotency_key: idempotencyKey,
  };
}

export function CaseWizard() {
  const { t, tEnum } = useI18n();
  const router = useRouter();
  const { project } = useProject();
  const policy = project.policy;
  const allowedProfiles: RunProfile[] =
    policy?.allowed_profiles && policy.allowed_profiles.length > 0 ? policy.allowed_profiles : ["local_trusted"];
  const [step, setStep] = useState<Step>("describe");
  const [draft, setDraft] = useState<Draft>({
    title: "",
    description: "",
    category: "ui_api_data",
    expectedKind: "predicate",
    expected: "",
    observedKind: "text",
    observed: "",
    sourceId: "",
    profile: policy?.default_profile ?? allowedProfiles[0] ?? "local_trusted",
    dataMode: "synthetic_only",
    budgets: {
      wall_seconds: policy?.budgets?.wall_seconds ?? 1800,
      max_candidates: policy?.budgets?.max_candidates ?? 100,
      max_llm_calls: policy?.budgets?.max_llm_calls ?? 20,
      max_tokens: policy?.budgets?.max_tokens ?? 100_000,
    },
    external: false,
  });
  const [artifacts, setArtifacts] = useState<ArtifactOut[]>([]);
  const [titleError, setTitleError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [partial, setPartial] = useState<{ caseId: string; failed: number } | null>(null);
  const keyRef = useRef<string | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const firstRender = useRef(true);

  const sources = useResource(`sources:${project.id}:wizard`, (signal) =>
    api.listSources(project.id, { limit: 100, signal }),
  );

  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    headingRef.current?.focus();
  }, [step]);

  const index = STEPS.indexOf(step);
  const update = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((prev) => ({ ...prev, [key]: value }));
  const setBudget = (key: keyof Draft["budgets"], value: string) =>
    setDraft((prev) => ({ ...prev, budgets: { ...prev.budgets, [key]: Number(value) } }));

  const goNext = () => {
    if (step === "describe" && !draft.title.trim()) {
      setTitleError(t("wizard.titleRequired"));
      return;
    }
    setTitleError(undefined);
    const next = STEPS[index + 1];
    if (next) setStep(next);
  };

  const submit = async () => {
    if (!draft.title.trim()) {
      setStep("describe");
      setTitleError(t("wizard.titleRequired"));
      return;
    }
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const created = await api.createCase(project.id, buildCaseCreate(draft, keyRef.current));
      const attachable = artifacts.filter((a) => a.status !== "REJECTED");
      const results = await Promise.allSettled(
        attachable.map((a) => api.attachArtifact(created.id, { artifact_id: a.id, role: a.role })),
      );
      const failed = results.filter((r) => r.status === "rejected").length;
      keyRef.current = null;
      if (failed > 0) {
        setPartial({ caseId: created.id, failed });
      } else {
        router.push(caseHref(created.id));
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const sourceOptions = [
    { value: "", label: t("wizard.noSource") },
    ...(sources.data?.items ?? []).map((s: SourceOut) => ({
      value: s.id,
      label: `${tEnum("sourceKind", s.kind)} · ${s.repo_uri_redacted ?? s.id}${s.commit_sha ? ` @ ${s.commit_sha.slice(0, 12)}` : ""}`,
    })),
  ];

  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("wizard.title")} subtitle={t("wizard.privacyNote")} />
      <ol className="flex flex-wrap gap-2 text-sm" aria-label={t("wizard.progress", { current: index + 1, total: STEPS.length })}>
        {STEPS.map((s, i) => (
          <li
            key={s}
            aria-current={s === step ? "step" : undefined}
            className={cx(
              "rounded-full border px-3 py-1",
              s === step ? "border-accent bg-accent-bg font-medium text-accent-text" : i < index ? "border-line text-fg" : "border-line text-muted",
            )}
          >
            <span className="tabular-nums">{i + 1}.</span> {t(`wizard.step.${s}` as MessageKey)}
          </li>
        ))}
      </ol>

      <Panel>
        <h3 ref={headingRef} tabIndex={-1} className="mb-3 text-base font-semibold focus:outline-none">
          {t(`wizard.step.${step}` as MessageKey)}{" "}
          <span className="text-sm font-normal text-muted">{t("wizard.progress", { current: index + 1, total: STEPS.length })}</span>
        </h3>

        {step === "describe" ? (
          <div className="space-y-3">
            <TextField
              label={t("wizard.caseTitle")}
              required
              maxLength={300}
              value={draft.title}
              error={titleError}
              onChange={(event) => update("title", event.target.value)}
            />
            <TextField
              label={t("wizard.report")}
              help={t("wizard.reportHelp")}
              multiline
              rows={6}
              maxLength={20_000}
              value={draft.description}
              onChange={(event) => update("description", event.target.value)}
            />
            <SelectField
              className="max-w-xs"
              label={t("wizard.category")}
              value={draft.category}
              onChange={(event) => update("category", event.target.value as CaseCategory)}
              options={CATEGORIES.map((value) => ({ value, label: tEnum("category", value) }))}
            />
          </div>
        ) : null}

        {step === "expectation" ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-[10rem_1fr]">
              <SelectField
                label={t("wizard.predicateKind")}
                value={draft.expectedKind}
                onChange={(event) => update("expectedKind", event.target.value as Draft["expectedKind"])}
                options={PREDICATE_KINDS.map((value) => ({ value, label: t(`wizard.kind.${value}` as MessageKey) }))}
              />
              <TextField
                label={t("wizard.expected")}
                help={t("wizard.expectedHelp")}
                maxLength={2000}
                value={draft.expected}
                onChange={(event) => update("expected", event.target.value)}
              />
            </div>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-[10rem_1fr]">
              <SelectField
                label={t("wizard.predicateKind")}
                value={draft.observedKind}
                onChange={(event) => update("observedKind", event.target.value as Draft["observedKind"])}
                options={PREDICATE_KINDS.map((value) => ({ value, label: t(`wizard.kind.${value}` as MessageKey) }))}
              />
              <TextField
                label={t("wizard.observed")}
                help={t("wizard.observedHelp")}
                maxLength={2000}
                value={draft.observed}
                onChange={(event) => update("observed", event.target.value)}
              />
            </div>
            {!draft.expected.trim() ? <Notice tone="warn">{t("wizard.noExpectedWarning")}</Notice> : null}
          </div>
        ) : null}

        {step === "environment" ? (
          <div className="space-y-4">
            <SelectField
              label={t("wizard.source")}
              value={draft.sourceId}
              onChange={(event) => update("sourceId", event.target.value)}
              options={sourceOptions}
              help={sources.data && sources.data.items.length === 0 ? t("wizard.noSources") : undefined}
            />
            {sources.error ? <ErrorView error={sources.error} onRetry={sources.reload} /> : null}
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <SelectField
                label={t("wizard.profile")}
                value={draft.profile}
                onChange={(event) => update("profile", event.target.value as RunProfile)}
                options={allowedProfiles.map((value) => ({ value, label: tEnum("profile", value) }))}
              />
              <SelectField
                label={t("wizard.dataMode")}
                value={draft.dataMode}
                onChange={(event) => update("dataMode", event.target.value as DataMode)}
                options={DATA_MODES.map((value) => ({ value, label: tEnum("dataMode", value) }))}
              />
            </div>
            <fieldset className="grid grid-cols-1 gap-3 md:grid-cols-4">
              <legend className="mb-1 text-sm font-medium">{t("wizard.budgets")}</legend>
              <TextField
                label={t("wizard.wallSeconds")}
                type="number"
                min={10}
                max={86_400}
                value={draft.budgets.wall_seconds}
                onChange={(event) => setBudget("wall_seconds", event.target.value)}
              />
              <TextField
                label={t("wizard.maxCandidates")}
                type="number"
                min={0}
                max={100_000}
                value={draft.budgets.max_candidates}
                onChange={(event) => setBudget("max_candidates", event.target.value)}
              />
              <TextField
                label={t("wizard.maxLlmCalls")}
                type="number"
                min={0}
                max={10_000}
                value={draft.budgets.max_llm_calls}
                onChange={(event) => setBudget("max_llm_calls", event.target.value)}
              />
              <TextField
                label={t("wizard.maxTokens")}
                type="number"
                min={0}
                max={100_000_000}
                value={draft.budgets.max_tokens}
                onChange={(event) => setBudget("max_tokens", event.target.value)}
              />
            </fieldset>
            <CheckboxField
              label={t("wizard.externalProvider")}
              help={policy?.external_provider_allowed ? t("wizard.externalWarning") : t("error.policyDenied")}
              checked={draft.external}
              disabled={!policy?.external_provider_allowed}
              onChange={(event) => update("external", event.target.checked)}
            />
          </div>
        ) : null}

        {step === "evidence" ? (
          <div className="space-y-4">
            <p className="text-sm text-muted">{t("wizard.evidenceHelp")}</p>
            <ArtifactUploader
              projectId={project.id}
              onUploaded={(artifact) => {
                rememberArtifactId(project.id, artifact.id);
                setArtifacts((prev) => [...prev, artifact]);
              }}
            />
            {artifacts.length > 0 ? (
              <ArtifactTable
                artifacts={artifacts}
                caption={t("artifacts.files")}
                onUpdate={(next) => setArtifacts((prev) => prev.map((a) => (a.id === next.id ? next : a)))}
              />
            ) : (
              <EmptyState>{t("wizard.evidenceNone")}</EmptyState>
            )}
          </div>
        ) : null}

        {step === "review" ? (
          <div className="space-y-4">
            <KeyValues
              items={[
                [t("wizard.caseTitle"), draft.title || "—"],
                [t("wizard.category"), tEnum("category", draft.category)],
                [t("wizard.expected"), draft.expected.trim() ? `${t(`wizard.kind.${draft.expectedKind}` as MessageKey)}: ${draft.expected}` : t("case.notSet")],
                [t("wizard.observed"), draft.observed.trim() ? `${t(`wizard.kind.${draft.observedKind}` as MessageKey)}: ${draft.observed}` : t("case.notSet")],
                [t("wizard.source"), sourceOptions.find((o) => o.value === draft.sourceId)?.label ?? "—"],
                [t("wizard.profile"), tEnum("profile", draft.profile)],
                [t("wizard.dataMode"), tEnum("dataMode", draft.dataMode)],
                [
                  t("wizard.budgets"),
                  `${draft.budgets.wall_seconds} s · ${draft.budgets.max_candidates} · ${draft.budgets.max_llm_calls} · ${draft.budgets.max_tokens}`,
                ],
                [t("case.externalProvider"), draft.external ? t("common.yes") : t("common.no")],
                [t("artifacts.files"), String(artifacts.filter((a) => a.status !== "REJECTED").length)],
              ]}
            />
            {!draft.expected.trim() ? <Notice tone="warn">{t("wizard.noExpectedWarning")}</Notice> : null}
            {artifacts.some((a) => a.status === "REJECTED") ? (
              <Notice tone="warn">{t("wizard.rejectedNotAttached")}</Notice>
            ) : null}
            <Notice tone="info">{t("wizard.privacyNote")}</Notice>
          </div>
        ) : null}

        {error ? (
          <div className="mt-4">
            <ErrorView error={error} />
          </div>
        ) : null}
        {partial ? (
          <div className="mt-4">
            <Notice tone="warn" live title={t("wizard.created")}>
              <p>{t("wizard.attachFailed", { count: partial.failed })}</p>
              <AppLink href={caseHref(partial.caseId)}>{t("common.open")}</AppLink>
            </Notice>
          </div>
        ) : null}

        <div className="mt-5 flex flex-wrap justify-between gap-2 border-t border-line pt-4">
          <Button onClick={() => setStep(STEPS[index - 1] ?? "describe")} disabled={index === 0 || busy}>
            {t("common.back")}
          </Button>
          {step === "review" ? (
            <Button variant="primary" onClick={submit} busy={busy} disabled={busy || !!partial}>
              {t("wizard.submit")}
            </Button>
          ) : (
            <Button variant="primary" onClick={goNext}>
              {t("common.next")}
            </Button>
          )}
        </div>
      </Panel>
    </div>
  );
}
