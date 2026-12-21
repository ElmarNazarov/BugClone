// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef } from "react";

import { Button, CheckboxGroup, Notice, SelectField, TextField } from "@/components/ui";
import {
  MAX_DELAY_MS,
  MAX_EVENTS,
  MAX_FAIL_FIRST_N,
  MAX_HOLD_MS,
  MAX_SCENARIOS,
  MAX_SEED,
  MAX_WINDOW,
  MIN_WINDOW,
  newScenario,
  redeliveryClaims,
  TCP_SCENARIOS,
  type FaultDraft,
  type FaultErrors,
  type FaultMessage,
  type ScenarioDraft,
} from "@/features/experiments/fault-profile";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import {
  FAILURE_MODES,
  FAULT_DIRECTIONS,
  FAULT_PROTOCOLS,
  FAULT_SCENARIO_KINDS,
  HTTP_METHODS,
  type FailureMode,
  type FaultDirection,
  type FaultProtocol,
  type FaultScenarioKind,
  type HttpMethod,
} from "@/lib/api/types";

/** Renders the validation messages of `validateFaultDraft` with the UI translator. */
export function faultTranslator(t: ReturnType<typeof useI18n>["t"]): (message: FaultMessage) => string {
  return (message) => {
    const { key, ...params } = message;
    return t(key, params as Record<string, number>);
  };
}

function FieldError({ message }: { message?: string }) {
  return message ? (
    <p className="mt-1 text-xs font-medium text-danger-fg" role="alert">
      {message}
    </p>
  ) : null;
}

function ScenarioEditor({
  index,
  scenario,
  protocol,
  errors,
  canRemove,
  onChange,
  onRemove,
  containerRef,
}: {
  index: number;
  scenario: ScenarioDraft;
  protocol: FaultProtocol;
  errors: Partial<Record<string, string>>;
  canRemove: boolean;
  onChange: (next: ScenarioDraft) => void;
  onRemove: () => void;
  containerRef: (node: HTMLFieldSetElement | null) => void;
}) {
  const { t, tEnum } = useI18n();
  const set = (patch: Partial<ScenarioDraft>) => onChange({ ...scenario, ...patch });
  const http = protocol === "http";
  const kinds = http ? FAULT_SCENARIO_KINDS : FAULT_SCENARIO_KINDS.filter((k) => TCP_SCENARIOS.includes(k) || k === scenario.kind);
  const modes = http ? FAILURE_MODES : FAILURE_MODES.filter((m) => m !== "http_503" || m === scenario.mode);
  const legend = t("fault.scenarioLegend", { index: index + 1, kind: tEnum("faultScenario", scenario.kind) });
  return (
    <fieldset ref={containerRef} className="min-w-0 space-y-3 rounded-md border border-line p-3">
      <legend className="px-1 text-sm font-semibold">{legend}</legend>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SelectField
          label={t("fault.kind")}
          value={scenario.kind}
          error={errors.kind}
          help={t(`fault.kindHelp.${scenario.kind}` as MessageKey)}
          onChange={(e) => {
            const kind = e.target.value as FaultScenarioKind;
            const fresh = newScenario(kind, protocol);
            onChange({ ...fresh, uid: scenario.uid, pathPrefix: scenario.pathPrefix, methods: kind === "duplicate" || scenario.kind === "duplicate" ? fresh.methods : scenario.methods });
          }}
          options={kinds.map((k) => ({ value: k, label: tEnum("faultScenario", k) }))}
        />
        {scenario.kind === "delay" ? (
          <>
            <TextField
              label={t("fault.delayMs")}
              type="number"
              inputMode="numeric"
              min={1}
              max={MAX_DELAY_MS}
              required
              value={scenario.delayMs}
              error={errors.delayMs}
              onChange={(e) => set({ delayMs: e.target.value })}
            />
            <TextField
              label={t("fault.jitterMs")}
              help={t("fault.jitterHelp")}
              type="number"
              inputMode="numeric"
              min={0}
              max={MAX_DELAY_MS}
              value={scenario.jitterMs}
              error={errors.jitterMs}
              onChange={(e) => set({ jitterMs: e.target.value })}
            />
          </>
        ) : null}
        {scenario.kind === "failure" || scenario.kind === "retry" ? (
          <SelectField
            label={t("fault.mode")}
            value={scenario.mode}
            error={errors.mode}
            onChange={(e) => set({ mode: e.target.value as FailureMode })}
            options={modes.map((m) => ({ value: m, label: tEnum("failureMode", m) }))}
          />
        ) : null}
        {scenario.kind === "failure" || scenario.kind === "duplicate" ? (
          <TextField
            label={t("fault.rate")}
            help={t("fault.rateHelp")}
            inputMode="decimal"
            required
            value={scenario.rate}
            error={errors.rate}
            onChange={(e) => set({ rate: e.target.value })}
          />
        ) : null}
        {scenario.kind === "retry" ? (
          <TextField
            label={t("fault.failFirstN")}
            help={t("fault.failFirstNHelp")}
            type="number"
            inputMode="numeric"
            min={1}
            max={MAX_FAIL_FIRST_N}
            required
            value={scenario.failFirstN}
            error={errors.failFirstN}
            onChange={(e) => set({ failFirstN: e.target.value })}
          />
        ) : null}
        {scenario.kind === "reorder" ? (
          <>
            <TextField
              label={t("fault.window")}
              help={t("fault.windowHelp")}
              type="number"
              inputMode="numeric"
              min={MIN_WINDOW}
              max={MAX_WINDOW}
              required
              value={scenario.window}
              error={errors.window}
              onChange={(e) => set({ window: e.target.value })}
            />
            <TextField
              label={t("fault.holdMs")}
              type="number"
              inputMode="numeric"
              min={1}
              max={MAX_HOLD_MS}
              value={scenario.holdMs}
              error={errors.holdMs}
              onChange={(e) => set({ holdMs: e.target.value })}
            />
          </>
        ) : null}
      </div>
      {http || scenario.methods.length > 0 || scenario.pathPrefix ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <div className="md:col-span-2">
            <CheckboxGroup
              legend={scenario.kind === "duplicate" ? t("fault.onlyMethods") : t("fault.methods")}
              options={HTTP_METHODS.map((m) => ({ value: m, label: m }))}
              value={scenario.methods}
              onChange={(methods: HttpMethod[]) => set({ methods })}
            />
            <p className="mt-1 text-xs text-muted">{scenario.kind === "duplicate" ? t("fault.onlyMethodsHelp") : t("fault.methodsHelp")}</p>
            <FieldError message={errors.methods} />
          </div>
          <TextField
            label={t("fault.pathPrefix")}
            help={t("fault.pathPrefixHelp")}
            value={scenario.pathPrefix}
            error={errors.pathPrefix}
            onChange={(e) => set({ pathPrefix: e.target.value })}
          />
        </div>
      ) : null}
      {canRemove ? (
        <Button variant="ghost" onClick={onRemove} aria-label={t("fault.removeNamed", { name: legend })}>
          {t("fault.remove")}
        </Button>
      ) : null}
    </fieldset>
  );
}

/**
 * Structured editor of a typed fault profile (FP-14): target service and leg, seeded scenarios with
 * their bounds, HTTP filters. Keyboard flow: adding a scenario focuses its kind; removing one
 * returns focus to "Add scenario".
 */
export function FaultProfileEditor({ draft, errors, onChange }: { draft: FaultDraft; errors: FaultErrors; onChange: (next: FaultDraft) => void }) {
  const { t, tEnum } = useI18n();
  const nodes = useRef(new Map<string, HTMLFieldSetElement>());
  const addButton = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<string | null>(null);
  const set = (patch: Partial<FaultDraft>) => onChange({ ...draft, ...patch });
  const claims = redeliveryClaims(draft);

  const register = (uid: string) => (node: HTMLFieldSetElement | null) => {
    if (node) {
      nodes.current.set(uid, node);
      if (pendingFocus.current === uid) {
        pendingFocus.current = null;
        node.querySelector("select")?.focus();
      }
    } else {
      nodes.current.delete(uid);
    }
  };

  return (
    <fieldset className="min-w-0 space-y-3">
      <legend className="text-sm font-semibold">{t("fault.title")}</legend>
      <p className="text-xs text-muted">{t("fault.help")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <TextField
          label={t("fault.targetService")}
          help={t("fault.targetServiceHelp")}
          required
          autoComplete="off"
          spellCheck={false}
          value={draft.targetService}
          error={errors.profile.targetService}
          onChange={(e) => set({ targetService: e.target.value })}
        />
        <TextField
          label={t("fault.port")}
          help={t("fault.portHelp")}
          type="number"
          inputMode="numeric"
          min={1}
          max={65535}
          value={draft.port}
          error={errors.profile.port}
          onChange={(e) => set({ port: e.target.value })}
        />
        <SelectField
          label={t("fault.protocol")}
          help={t(`fault.protocolHelp.${draft.protocol}` as MessageKey)}
          value={draft.protocol}
          onChange={(e) => set({ protocol: e.target.value as FaultProtocol })}
          options={FAULT_PROTOCOLS.map((p) => ({ value: p, label: tEnum("faultProtocol", p) }))}
        />
        <SelectField
          label={t("fault.direction")}
          help={t(`fault.directionHelp.${draft.direction}` as MessageKey)}
          value={draft.direction}
          onChange={(e) => set({ direction: e.target.value as FaultDirection })}
          options={FAULT_DIRECTIONS.map((d) => ({ value: d, label: tEnum("faultDirection", d) }))}
        />
        <TextField
          label={t("fault.seed")}
          help={t("fault.seedHelp")}
          type="number"
          inputMode="numeric"
          min={0}
          max={MAX_SEED}
          value={draft.seed}
          error={errors.profile.seed}
          onChange={(e) => set({ seed: e.target.value })}
        />
        <TextField
          label={t("fault.maxEvents")}
          help={t("fault.maxEventsHelp")}
          type="number"
          inputMode="numeric"
          min={1}
          max={MAX_EVENTS}
          value={draft.maxEvents}
          error={errors.profile.maxEvents}
          onChange={(e) => set({ maxEvents: e.target.value })}
        />
      </div>
      <div className="space-y-3">
        {draft.scenarios.map((scenario, index) => (
          <ScenarioEditor
            key={scenario.uid}
            index={index}
            scenario={scenario}
            protocol={draft.protocol}
            errors={errors.scenarios[scenario.uid] ?? {}}
            canRemove={draft.scenarios.length > 1}
            containerRef={register(scenario.uid)}
            onChange={(next) => set({ scenarios: draft.scenarios.map((s) => (s.uid === scenario.uid ? next : s)) })}
            onRemove={() => {
              set({ scenarios: draft.scenarios.filter((s) => s.uid !== scenario.uid) });
              addButton.current?.focus();
            }}
          />
        ))}
      </div>
      <FieldError message={errors.profile.scenarios} />
      <div className="flex flex-wrap items-center gap-3">
        <Button
          ref={addButton}
          variant="secondary"
          disabled={draft.scenarios.length >= MAX_SCENARIOS}
          onClick={() => {
            const next = newScenario(draft.protocol === "tcp" ? "failure" : "delay", draft.protocol);
            pendingFocus.current = next.uid;
            set({ scenarios: [...draft.scenarios, next] });
          }}
        >
          {t("fault.add")}
        </Button>
        <span className="text-xs text-muted">{t("fault.count", { count: draft.scenarios.length, max: MAX_SCENARIOS })}</span>
      </div>
      {draft.protocol === "tcp" ? <Notice tone="info">{t("fault.tcpNote")}</Notice> : null}
      {claims.length > 0 ? (
        <Notice tone="warn" title={t("fault.redeliveryTitle")}>
          {t("fault.redeliveryHelp")}
        </Notice>
      ) : null}
    </fieldset>
  );
}
