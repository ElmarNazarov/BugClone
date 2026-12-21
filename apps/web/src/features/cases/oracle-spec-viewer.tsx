// SPDX-License-Identifier: Apache-2.0
"use client";

import { type ReactNode } from "react";

import { Badge, DataTable, JsonView, KeyValues, Mono, Notice, Td } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import type {
  CommandAction,
  CompareCheck,
  EventAction,
  HttpAction,
  OracleSpec,
  Selector,
  SqlObserveAction,
  TestPlan,
  UiAction,
  ValueRef,
  WaitAction,
} from "@/lib/api/types";

type Action = HttpAction | UiAction | CommandAction | SqlObserveAction | WaitAction | EventAction;
type Check = OracleSpec["expected"][number];

function describeSelector(selector: Selector | null | undefined): string {
  if (!selector) return "";
  if (selector.testid) return `[data-testid=${selector.testid}]`;
  if (selector.role) return `role=${selector.role}${selector.name ? `[name="${selector.name}"]` : ""}`;
  if (selector.text) return `text="${selector.text}"`;
  return selector.css ?? "";
}

/** The API returns normalized references; authored specs may still carry the shorthand (GAP-01). */
function describeValueRef(ref: ValueRef | string | number | boolean | null | undefined): string {
  if (ref === null || ref === undefined || typeof ref !== "object") {
    return typeof ref === "string" && /^(response|sql|command|var|status)\./u.test(ref) ? ref : JSON.stringify(ref ?? null);
  }
  if (ref.source === "literal") return JSON.stringify(ref.value ?? null);
  return [ref.source, ref.ref, ref.path].filter(Boolean).join(".");
}

const OPS: Record<string, string> = {
  eq: "==",
  ne: "!=",
  lt: "<",
  le: "<=",
  gt: ">",
  ge: ">=",
  contains: "contains",
  not_contains: "not contains",
  matches: "matches",
};

/** Human-readable one-liner for a typed check (the DSL is closed, see bugclone_domain.models.oracle). */
export function describeCheck(check: Check): string {
  switch (check.kind) {
    case "http_status":
      return `status(${check.request}) ${check.one_of ? `in [${check.one_of.join(", ")}]` : `== ${check.equals ?? "?"}`}`;
    case "json_field":
      return `${check.request} ${check.path}${check.exists !== undefined && check.exists !== null ? (check.exists ? " exists" : " absent") : ` == ${JSON.stringify(check.equals ?? null)}`}`;
    case "compare":
      return `${describeValueRef((check as CompareCheck).left)} ${OPS[check.operator] ?? check.operator} ${describeValueRef(check.right)}`;
    case "ui_visible":
      return `${describeSelector(check.target)} ${check.visible === false ? "hidden" : "visible"}`;
    case "ui_text":
      return `${describeSelector(check.target)} ${check.equals !== undefined && check.equals !== null ? `== "${check.equals}"` : check.contains ? `contains "${check.contains}"` : `matches /${check.regex ?? ""}/`}`;
    case "sql_value":
      return `sql(${check.observation})${check.path ?? "$[0]"} ${OPS[check.operator ?? "eq"]} ${JSON.stringify(check.value ?? null)}`;
    case "command_exit":
      return `exit(${check.command}) == ${check.equals ?? 0}`;
    case "command_json":
      return `${check.command} ${check.path} ${OPS[check.operator ?? "eq"]} ${JSON.stringify(check.value ?? null)}`;
    case "no_marker":
      return `no "${check.marker}" in ${check.source ?? "logs"}${check.service ? `(${check.service})` : ""}`;
    default:
      return JSON.stringify(check);
  }
}

export function describeAction(action: Action): string {
  switch (action.kind) {
    case "http":
      return `http ${action.request}${action.save_as ? ` → ${action.save_as}` : ""}`;
    case "ui":
      return `ui[${action.browser ?? "chromium"}] ${action.steps
        .map((step) => `${step.action}${step.url ? ` ${step.url}` : ""}${step.target ? ` ${describeSelector(step.target)}` : ""}`)
        .join(" → ")}`;
    case "command":
      return `command ${action.command}`;
    case "sql_observe":
      return `sql ${action.observation}`;
    case "wait":
      return `wait ${action.ms} ms`;
    case "event":
      return `event ${action.event_plan_ref}`;
    default:
      return JSON.stringify(action);
  }
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h4 className="text-xs font-semibold uppercase tracking-wide text-muted">{title}</h4>
      {children}
    </section>
  );
}

function ActionList({ actions }: { actions: Action[] | undefined }) {
  const { t } = useI18n();
  if (!actions || actions.length === 0) return <p className="text-sm text-muted">{t("oracle.empty")}</p>;
  return (
    <ol className="list-decimal space-y-1 pl-5 text-sm">
      {actions.map((action, index) => (
        <li key={index}>
          <Mono>{describeAction(action)}</Mono>
        </li>
      ))}
    </ol>
  );
}

function CheckList({ checks }: { checks: Check[] | undefined }) {
  const { t } = useI18n();
  if (!checks || checks.length === 0) return <p className="text-sm text-muted">{t("oracle.empty")}</p>;
  return (
    <ul className="space-y-1 text-sm">
      {checks.map((check, index) => (
        <li key={check.id ?? index} className="flex flex-wrap items-baseline gap-2">
          <Badge>{check.id ?? `rule-${index + 1}`}</Badge>
          <Mono>{describeCheck(check)}</Mono>
          {check.description ? <span className="text-muted">{check.description}</span> : null}
        </li>
      ))}
    </ul>
  );
}

/** Read-only, structured rendering of an OracleSpec for plan review before LAUNCH_PLAN approval. */
export function OracleSpecViewer({ oracle }: { oracle: OracleSpec }) {
  const { t, formatNumber } = useI18n();
  const requests = Object.entries(oracle.requests ?? {});
  const sql = Object.entries(oracle.sql_observations ?? {});
  const commands = Object.entries(oracle.commands ?? {});
  const ref = oracle.reference_failure;
  const match = oracle.match ?? {};
  return (
    <div className="space-y-5">
      <KeyValues
        items={[
          [t("oracle.id"), <Mono key="id">{oracle.oracle_id}</Mono>],
          oracle.description ? [t("common.description"), oracle.description] : null,
          [t("oracle.repetitions"), formatNumber(oracle.repetitions ?? 3)],
        ]}
      />
      {oracle.symptom_only ? <Notice tone="warn">{t("oracle.symptomOnly")}</Notice> : null}

      <Section title={t("oracle.requests")}>
        {requests.length === 0 ? (
          <p className="text-sm text-muted">{t("oracle.empty")}</p>
        ) : (
          <DataTable
            caption={t("oracle.requests")}
            headers={[t("common.name"), t("oracle.method"), t("oracle.path"), t("oracle.service"), t("oracle.actor")]}
          >
            {requests.map(([name, request]) =>
              request ? (
                <tr key={name}>
                  <Td>
                    <Mono>{name}</Mono>
                  </Td>
                  <Td>{request.method ?? "GET"}</Td>
                  <Td className="break-all">
                    <Mono>{request.path}</Mono>
                    {request.operation_id ? <span className="ml-1 text-xs text-muted">{request.operation_id}</span> : null}
                  </Td>
                  <Td>{request.service ?? "api"}</Td>
                  <Td>{request.actor ?? "—"}</Td>
                </tr>
              ) : null,
            )}
          </DataTable>
        )}
      </Section>

      {sql.length > 0 ? (
        <Section title={t("oracle.sql")}>
          <ul className="space-y-1 text-sm">
            {sql.map(([name, observation]) => (
              <li key={name}>
                <Mono>{name}</Mono>: <Mono className="break-all">{observation?.sql}</Mono>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {commands.length > 0 ? (
        <Section title={t("oracle.commands")}>
          <ul className="space-y-1 text-sm">
            {commands.map(([name, command]) => (
              <li key={name}>
                <Mono>{name}</Mono>: <Mono>{command?.argv.join(" ")}</Mono>{" "}
                <span className="text-xs text-muted">
                  ({command?.service}, {command?.cwd_relative ?? "."})
                </span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      <div className="grid grid-cols-1 gap-5 md:grid-cols-3">
        <Section title={t("oracle.setup")}>
          <ActionList actions={oracle.setup as Action[] | undefined} />
        </Section>
        <Section title={t("oracle.actions")}>
          <ActionList actions={oracle.actions as Action[] | undefined} />
        </Section>
        <Section title={t("oracle.observe")}>
          <ActionList actions={oracle.observe as Action[] | undefined} />
        </Section>
      </div>

      <Section title={t("oracle.preconditions")}>
        <CheckList checks={oracle.preconditions as Check[] | undefined} />
      </Section>
      <Section title={t("oracle.expected")}>
        <CheckList checks={oracle.expected as Check[]} />
      </Section>

      <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
        <Section title={t("oracle.referenceFailure")}>
          <KeyValues
            items={[
              [t("oracle.category"), ref.category],
              [t("oracle.predicate"), <Mono key="p">{ref.predicate}</Mono>],
              [t("oracle.markers"), (ref.stable_markers ?? []).join(", ") || "—"],
              [t("oracle.operation"), ref.operation_id ?? "—"],
              [t("oracle.httpStatus"), ref.http_status ?? "—"],
              [t("oracle.errorCode"), ref.error_code ?? "—"],
            ]}
          />
        </Section>
        <Section title={t("oracle.matchPolicy")}>
          <ul className="space-y-1 text-sm">
            {(
              [
                "require_preconditions",
                "require_same_predicate",
                "require_no_infra_failure",
                "require_same_operation",
                "require_stable_markers",
              ] as const
            ).map((key) => (
              <li key={key} className="flex items-center gap-2">
                <Badge tone={match[key] === false ? "warn" : "ok"}>{match[key] === false ? t("common.no") : t("common.yes")}</Badge>
                {t(`match.${key}`)}
              </li>
            ))}
          </ul>
        </Section>
      </div>

      <Section title={t("oracle.negativeControl")}>
        {oracle.negative_control ? (
          <KeyValues
            items={[
              [t("oracle.fixtureRef"), <Mono key="f">{oracle.negative_control.fixture_ref}</Mono>],
              [t("common.description"), oracle.negative_control.description ?? "—"],
            ]}
          />
        ) : (
          <Notice tone="warn">{t("oracle.noNegativeControl")}</Notice>
        )}
      </Section>

      {(oracle.normalization?.dynamic_fields?.length ?? 0) > 0 || (oracle.normalization?.patterns?.length ?? 0) > 0 ? (
        <Section title={t("oracle.normalization")}>
          <p className="text-sm">
            {[...(oracle.normalization?.dynamic_fields ?? []), ...(oracle.normalization?.patterns ?? [])].join(", ")}
          </p>
        </Section>
      ) : null}

      {Object.keys(oracle.variables ?? {}).length > 0 ? (
        <Section title={t("oracle.variables")}>
          <JsonView value={oracle.variables} />
        </Section>
      ) : null}
    </div>
  );
}

export function PlanSummary({ plan }: { plan: TestPlan }) {
  const { t } = useI18n();
  return (
    <div className="space-y-4">
      <KeyValues
        items={[
          [t("plan.planId"), <Mono key="id">{plan.plan_id}</Mono>],
          [t("plan.planner"), plan.provenance?.planner ?? "deterministic"],
          [t("plan.hypotheses"), (plan.hypothesis_ids ?? []).join(", ") || "—"],
          [t("plan.missing"), (plan.missing_inputs ?? []).join("; ") || "—"],
          [t("plan.fixture"), plan.fixture_strategy?.data_mode ?? "synthetic_only"],
        ]}
      />
      <OracleSpecViewer oracle={plan.oracle} />
      <JsonView value={plan} />
    </div>
  );
}
