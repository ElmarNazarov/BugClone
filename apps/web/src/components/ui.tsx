// SPDX-License-Identifier: Apache-2.0
"use client";

/**
 * Small accessible UI primitives. Every form control is rendered with a visible <label>, help and
 * error text are linked through aria-describedby, and all interactive elements keep the global
 * :focus-visible outline.
 */
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ComponentPropsWithRef,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";

import { AppLink } from "@/components/link";
import { useI18n } from "@/i18n/provider";
import { toneFor, type EnumKind, type Tone } from "@/lib/status";

export function cx(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(" ");
}

// ------------------------------------------------------------------------------------------ buttons
type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

const BUTTON_BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-md border px-3 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60";
const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary: "border-transparent bg-accent text-accent-fg hover:bg-accent-strong",
  secondary: "border-control bg-surface text-fg hover:bg-surface-2",
  danger: "border-transparent bg-danger-solid text-white hover:opacity-90",
  ghost: "border-transparent bg-transparent text-fg hover:bg-surface-2",
};

export function Button({
  variant = "secondary",
  className,
  type = "button",
  busy = false,
  children,
  ...rest
}: ComponentPropsWithRef<"button"> & { variant?: ButtonVariant; busy?: boolean }) {
  return (
    <button
      type={type}
      className={cx(BUTTON_BASE, BUTTON_VARIANTS[variant], className)}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy ? <Spinner /> : null}
      {children}
    </button>
  );
}

export function LinkButton({
  href,
  variant = "secondary",
  className,
  children,
}: {
  href: string;
  variant?: ButtonVariant;
  className?: string;
  children: ReactNode;
}) {
  return (
    <AppLink href={href} className={cx(BUTTON_BASE, BUTTON_VARIANTS[variant], "no-underline", className)}>
      {children}
    </AppLink>
  );
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span
      className="inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent"
      role={label ? "status" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    />
  );
}

// ------------------------------------------------------------------------------------------ badges
const TONE_CLASSES: Record<Tone, string> = {
  neutral: "bg-neutral-bg text-neutral-fg border-neutral-line",
  info: "bg-info-bg text-info-fg border-info-line",
  ok: "bg-ok-bg text-ok-fg border-ok-line",
  warn: "bg-warn-bg text-warn-fg border-warn-line",
  danger: "bg-danger-bg text-danger-fg border-danger-line",
  accent: "bg-accent-bg text-accent-text border-accent-line",
};

export function Badge({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={cx(
        // Wraps instead of overflowing narrow columns (phones, sidebars): WCAG 1.4.10 reflow.
        "inline-flex max-w-full items-center rounded border px-1.5 py-0.5 text-xs font-medium [overflow-wrap:anywhere] sm:whitespace-nowrap",
        TONE_CLASSES[tone],
      )}
    >
      {children}
    </span>
  );
}

/** Translated, colour-coded enum value. The raw code is kept in the tooltip for copy/paste. */
export function EnumBadge({ kind, value }: { kind: EnumKind; value: string | null | undefined }) {
  const { tEnum } = useI18n();
  if (!value) return <span className="text-muted">—</span>;
  return (
    <Badge tone={toneFor(kind, value)} title={value}>
      {tEnum(kind, value)}
    </Badge>
  );
}

// ------------------------------------------------------------------------------------------ layout
export function PageHeader({
  title,
  subtitle,
  actions,
  meta,
  level = 1,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  meta?: ReactNode;
  /** Use 2 inside a frame that already renders the page's <h1> (e.g. project sections). */
  level?: 1 | 2;
}) {
  const Heading = level === 1 ? "h1" : "h2";
  return (
    <header className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <Heading className={level === 1 ? "text-xl font-semibold tracking-tight" : "text-lg font-semibold"}>
          {title}
        </Heading>
        {subtitle ? <p className="mt-0.5 text-sm text-muted">{subtitle}</p> : null}
        {meta ? <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">{meta}</div> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function Panel({
  title,
  actions,
  children,
  className,
  headingLevel = 2,
  id,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  headingLevel?: 2 | 3;
  id?: string;
}) {
  const Heading = headingLevel === 2 ? "h2" : "h3";
  const headingId = useId();
  return (
    <section
      id={id}
      aria-labelledby={title ? headingId : undefined}
      className={cx("rounded-lg border border-line bg-surface p-4", className)}
    >
      {title || actions ? (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title ? (
            <Heading id={headingId} className="text-sm font-semibold uppercase tracking-wide text-muted">
              {title}
            </Heading>
          ) : (
            <span />
          )}
          {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  );
}

export function KeyValues({ items }: { items: Array<[ReactNode, ReactNode] | null | false> }) {
  return (
    <dl className="grid grid-cols-[fit-content(45%)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-sm">
      {items.filter(Boolean).map((item, index) => {
        const [key, value] = item as [ReactNode, ReactNode];
        return (
          <div key={index} className="contents">
            <dt className="min-w-0 break-words text-muted">{key}</dt>
            <dd className="min-w-0 break-words">{value ?? "—"}</dd>
          </div>
        );
      })}
    </dl>
  );
}

export function Mono({ children, className, title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <code title={title} className={cx("rounded bg-surface-2 px-1 py-0.5 font-mono text-[0.8125rem]", className)}>
      {children}
    </code>
  );
}

/** Shortened opaque id with the full value in the tooltip. */
export function ShortId({ value, length = 10 }: { value: string | null | undefined; length?: number }) {
  if (!value) return <span className="text-muted">—</span>;
  const short = value.length > length + 1 ? `${value.slice(0, length)}…` : value;
  return (
    <code title={value} className="font-mono text-[0.8125rem]">
      {short}
    </code>
  );
}

// ------------------------------------------------------------------------------------------ feedback
export function Notice({
  tone = "info",
  title,
  children,
  live = false,
}: {
  tone?: Tone;
  title?: ReactNode;
  children?: ReactNode;
  live?: boolean;
}) {
  const role = live ? (tone === "danger" ? "alert" : "status") : undefined;
  return (
    <div role={role} className={cx("rounded-md border px-3 py-2 text-sm", TONE_CLASSES[tone])}>
      {title ? <p className="font-semibold">{title}</p> : null}
      {children ? <div className={title ? "mt-0.5" : undefined}>{children}</div> : null}
    </div>
  );
}

export function Loading({ label }: { label?: string }) {
  const { t } = useI18n();
  return (
    <p className="flex items-center gap-2 py-3 text-sm text-muted" role="status">
      <Spinner />
      {label ?? t("common.loading")}
    </p>
  );
}

export function EmptyState({ children }: { children: ReactNode }) {
  return <p className="rounded-md border border-dashed border-line px-3 py-6 text-center text-sm text-muted">{children}</p>;
}

export function ProgressBar({ value, max, label }: { value: number; max: number | null; label: string }) {
  const known = max !== null && max > 0;
  const percent = known ? Math.min(100, Math.max(0, (value / max) * 100)) : null;
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={known ? max : undefined}
      aria-valuenow={known ? value : undefined}
      aria-valuetext={label}
      className="h-2 w-full overflow-hidden rounded-full bg-surface-2"
    >
      <div
        className={cx("h-full rounded-full bg-accent", percent === null && "w-1/3 animate-pulse")}
        style={percent !== null ? { width: `${percent}%` } : undefined}
      />
    </div>
  );
}

export function Meter({ label, used, limit, valueText }: { label: string; used: number; limit: number; valueText: string }) {
  const ratio = limit > 0 ? used / limit : 0;
  const tone = ratio >= 1 ? "bg-danger-solid" : ratio >= 0.8 ? "bg-warn-solid" : "bg-accent";
  return (
    <div className="text-sm">
      <div className="mb-1 flex justify-between gap-2">
        <span>{label}</span>
        <span className="tabular-nums text-muted">{valueText}</span>
      </div>
      <div
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={Math.min(used, limit)}
        aria-valuetext={valueText}
        className="h-1.5 w-full overflow-hidden rounded-full bg-surface-2"
      >
        <div className={cx("h-full rounded-full", tone)} style={{ width: `${Math.min(100, ratio * 100)}%` }} />
      </div>
    </div>
  );
}

export function CopyButton({ value, label }: { value: string; label: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);
  return (
    <Button
      variant="ghost"
      className="px-1.5 py-0.5 text-xs"
      aria-label={copied ? t("common.copiedValue", { label }) : t("common.copyValue", { label })}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          if (timer.current) clearTimeout(timer.current);
          timer.current = setTimeout(() => setCopied(false), 1500);
        } catch {
          setCopied(false);
        }
      }}
    >
      {copied ? t("common.copied") : t("common.copy")}
    </Button>
  );
}

export function JsonView({ value, label }: { value: unknown; label?: string }) {
  const { t } = useI18n();
  return (
    <details className="group text-sm">
      <summary className="cursor-pointer select-none text-accent-text">
        <span className="group-open:hidden">{label ?? t("common.showJson")}</span>
        <span className="hidden group-open:inline">{t("common.hideJson")}</span>
      </summary>
      <pre className="mt-2 max-h-96 overflow-auto rounded-md border border-line bg-surface-2 p-3 font-mono text-xs">
        {JSON.stringify(value, null, 2)}
      </pre>
    </details>
  );
}

// ------------------------------------------------------------------------------------------ tables
export function DataTable({
  caption,
  headers,
  children,
  captionHidden = true,
}: {
  caption: string;
  headers: ReactNode[];
  children: ReactNode;
  captionHidden?: boolean;
}) {
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full border-collapse text-left text-sm">
        <caption className={captionHidden ? "sr-only" : "px-3 py-2 text-left font-medium"}>{caption}</caption>
        <thead className="bg-surface-2 text-xs uppercase tracking-wide text-muted">
          <tr>
            {headers.map((header, index) => (
              <th key={index} scope="col" className="whitespace-nowrap px-3 py-2 font-semibold">
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

export function Td({ children, className, colSpan }: { children?: ReactNode; className?: string; colSpan?: number }) {
  return (
    <td colSpan={colSpan} className={cx("px-3 py-2 align-top", className)}>
      {children}
    </td>
  );
}

export function LoadMore({ hasMore, loading, onClick }: { hasMore: boolean; loading: boolean; onClick: () => void }) {
  const { t } = useI18n();
  if (!hasMore) return null;
  return (
    <div className="mt-3 flex justify-center">
      <Button onClick={onClick} disabled={loading} busy={loading}>
        {t("common.loadMore")}
      </Button>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ forms
const CONTROL =
  "block w-full rounded-md border border-control bg-surface px-2.5 py-1.5 text-sm text-fg placeholder:text-subtle aria-[invalid=true]:border-danger-line";

interface FieldShellProps {
  label: ReactNode;
  help?: ReactNode;
  error?: ReactNode;
  required?: boolean;
  className?: string;
}

function useFieldIds(help?: ReactNode, error?: ReactNode) {
  const id = useId();
  const helpId = help ? `${id}-help` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [helpId, errorId].filter(Boolean).join(" ") || undefined;
  return { id, helpId, errorId, describedBy };
}

function FieldText({ helpId, help, errorId, error }: { helpId?: string; help?: ReactNode; errorId?: string; error?: ReactNode }) {
  return (
    <>
      {help ? (
        <p id={helpId} className="mt-1 text-xs text-muted">
          {help}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className="mt-1 text-xs font-medium text-danger-fg">
          {error}
        </p>
      ) : null}
    </>
  );
}

function RequiredMark({ required }: { required?: boolean }) {
  return required ? (
    <span aria-hidden="true" className="ml-0.5 text-danger-fg">
      *
    </span>
  ) : null;
}

export function TextField({
  label,
  help,
  error,
  required,
  className,
  multiline = false,
  rows = 4,
  ...input
}: FieldShellProps &
  Omit<InputHTMLAttributes<HTMLInputElement> & TextareaHTMLAttributes<HTMLTextAreaElement>, "id"> & {
    multiline?: boolean;
    rows?: number;
  }) {
  const { id, helpId, errorId, describedBy } = useFieldIds(help, error);
  const common = {
    id,
    required,
    "aria-describedby": describedBy,
    "aria-invalid": error ? true : undefined,
  };
  return (
    <div className={className}>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
        <RequiredMark required={required} />
      </label>
      {multiline ? (
        <textarea
          {...(input as TextareaHTMLAttributes<HTMLTextAreaElement>)}
          {...common}
          rows={rows}
          className={cx(CONTROL, "font-[inherit]")}
        />
      ) : (
        <input {...(input as InputHTMLAttributes<HTMLInputElement>)} {...common} className={CONTROL} />
      )}
      <FieldText helpId={helpId} help={help} errorId={errorId} error={error} />
    </div>
  );
}

export function SelectField({
  label,
  help,
  error,
  required,
  className,
  options,
  ...select
}: FieldShellProps &
  Omit<SelectHTMLAttributes<HTMLSelectElement>, "id"> & {
    options: Array<{ value: string; label: string }>;
  }) {
  const { id, helpId, errorId, describedBy } = useFieldIds(help, error);
  return (
    <div className={className}>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
        <RequiredMark required={required} />
      </label>
      <select
        {...select}
        id={id}
        required={required}
        aria-describedby={describedBy}
        aria-invalid={error ? true : undefined}
        className={CONTROL}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <FieldText helpId={helpId} help={help} errorId={errorId} error={error} />
    </div>
  );
}

export function CheckboxField({
  label,
  help,
  className,
  ...input
}: { label: ReactNode; help?: ReactNode; className?: string } & Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "id" | "type"
>) {
  const { id, helpId, describedBy } = useFieldIds(help);
  return (
    <div className={cx("flex items-start gap-2", className)}>
      <input
        {...input}
        id={id}
        type="checkbox"
        aria-describedby={describedBy}
        className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--bc-accent)]"
      />
      <div>
        <label htmlFor={id} className="text-sm">
          {label}
        </label>
        {help ? (
          <p id={helpId} className="text-xs text-muted">
            {help}
          </p>
        ) : null}
      </div>
    </div>
  );
}

/** A group of checkboxes for multi-select enums (fieldset + legend for screen readers). */
export function CheckboxGroup<T extends string>({
  legend,
  options,
  value,
  onChange,
  disabled,
}: {
  legend: ReactNode;
  options: Array<{ value: T; label: string }>;
  value: readonly T[];
  onChange: (next: T[]) => void;
  disabled?: boolean;
}) {
  return (
    <fieldset className="min-w-0">
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {options.map((option) => (
          <CheckboxField
            key={option.value}
            label={option.label}
            checked={value.includes(option.value)}
            disabled={disabled}
            onChange={(event) =>
              onChange(
                event.target.checked
                  ? [...value, option.value]
                  : value.filter((item) => item !== option.value),
              )
            }
          />
        ))}
      </div>
    </fieldset>
  );
}

/** Filter controls of a list: a fieldset with an (optionally hidden) legend, responsive grid. */
export function FilterBar({ legend, children, columns = 3 }: { legend: string; children: ReactNode; columns?: 2 | 3 | 4 }) {
  const grid = columns === 2 ? "sm:grid-cols-2" : columns === 4 ? "sm:grid-cols-2 lg:grid-cols-4" : "sm:grid-cols-3";
  return (
    <fieldset className={cx("grid min-w-0 gap-3", grid)}>
      <legend className="sr-only">{legend}</legend>
      {children}
    </fieldset>
  );
}

/** Polite live region announcing list/status changes to screen readers (NFR-27 status updates). */
export function LiveStatus({ message }: { message: string }) {
  return (
    <p role="status" aria-live="polite" aria-atomic="true" className="sr-only">
      {message}
    </p>
  );
}

// ------------------------------------------------------------------------------------------ tabs
export interface TabItem {
  id: string;
  label: ReactNode;
  content: ReactNode;
}

/** WAI-ARIA tabs with roving focus (arrow keys, Home, End). */
export function Tabs({ label, items, initial }: { label: string; items: TabItem[]; initial?: string }) {
  const [active, setActive] = useState(initial ?? items[0]?.id ?? "");
  const baseId = useId();
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  const index = Math.max(
    0,
    items.findIndex((item) => item.id === active),
  );
  const focusAt = (next: number) => {
    const item = items[(next + items.length) % items.length];
    if (!item) return;
    setActive(item.id);
    refs.current[item.id]?.focus();
  };
  return (
    <div>
      <div role="tablist" aria-label={label} className="mb-4 flex flex-wrap gap-1 border-b border-line">
        {items.map((item, i) => {
          const selected = i === index;
          return (
            <button
              key={item.id}
              ref={(el) => {
                refs.current[item.id] = el;
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${item.id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel-${item.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActive(item.id)}
              onKeyDown={(event) => {
                if (event.key === "ArrowRight") focusAt(i + 1);
                else if (event.key === "ArrowLeft") focusAt(i - 1);
                else if (event.key === "Home") focusAt(0);
                else if (event.key === "End") focusAt(items.length - 1);
                else return;
                event.preventDefault();
              }}
              className={cx(
                "-mb-px border-b-2 px-3 py-2 text-sm font-medium",
                selected ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg",
              )}
            >
              {item.label}
            </button>
          );
        })}
      </div>
      {items.map((item, i) => (
        <div
          key={item.id}
          role="tabpanel"
          id={`${baseId}-panel-${item.id}`}
          aria-labelledby={`${baseId}-tab-${item.id}`}
          hidden={i !== index}
        >
          {i === index ? item.content : null}
        </div>
      ))}
    </div>
  );
}
