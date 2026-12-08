import { useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { AlertOctagon, AlertTriangle, ArrowLeft, CheckCircle2, HelpCircle, Info } from "lucide-react";
import { humanize, tone } from "@/lib/format";
import { useHelp } from "./Overlay";

export function PageHeader({ title, subtitle, actions, back, help }: {
  title: string; subtitle?: ReactNode; actions?: ReactNode; back?: { to: string; label: string }; help?: ReactNode;
}) {
  const openHelp = useHelp();
  return (
    <div className="mb-4">
      {back && (
        <Link to={back.to} className="mb-1 inline-flex items-center gap-1 text-[13px] text-ink-soft no-underline hover:text-ink">
          <ArrowLeft size={14} aria-hidden /> {back.label}
        </Link>
      )}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="truncate">{title}</h1>
          {subtitle && <p className="mt-0.5 text-[14px] text-ink-muted">{subtitle}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions}
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => openHelp(title, help)} aria-label={`Help for ${title}`}>
            <HelpCircle size={16} aria-hidden /> Help
          </button>
        </div>
      </div>
    </div>
  );
}

export function Card({ title, actions, children, className = "", bodyClass = "card-body" }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; bodyClass?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <div className="card-header">
          {title ? <h2 className="card-title">{title}</h2> : <span />}
          {actions && <div className="flex items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={bodyClass}>{children}</div>
    </section>
  );
}

export function Kpi({ label, value, sub, toneName }: { label: string; value: ReactNode; sub?: ReactNode; toneName?: "ok" | "bad" }) {
  return (
    <div className="card p-4">
      <div className="text-[12px] font-semibold uppercase tracking-wider text-ink-muted">{label}</div>
      <div className={`num mt-1 text-[24px] font-semibold ${toneName === "bad" ? "text-bad" : toneName === "ok" ? "text-ok" : ""}`}>{value}</div>
      {sub && <div className="mt-0.5 text-[12px] text-ink-muted">{sub}</div>}
    </div>
  );
}

export function Badge({ status, label, toneName }: { status?: string; label?: ReactNode; toneName?: string }) {
  const t = toneName || tone(status);
  return <span className={`chip tone-${t}`}>{label ?? humanize(status)}</span>;
}

const ALERT_ICON = { ok: CheckCircle2, warn: AlertTriangle, bad: AlertOctagon, info: Info };
const ALERT_CLS = {
  ok: "bg-brand-50 border-brand-200",
  warn: "bg-warn-bg border-[#e9c46a]",
  bad: "bg-bad-bg border-[#f1a9a3]",
  info: "bg-info-bg border-[#a9c7ec]",
};
export function Alert({ tone: t = "info", title, children, action }: { tone?: "ok" | "warn" | "bad" | "info"; title?: ReactNode; children?: ReactNode; action?: ReactNode }) {
  const Icon = ALERT_ICON[t];
  return (
    <div role={t === "bad" ? "alert" : "status"} className={`flex items-start gap-3 rounded-lg border p-3 ${ALERT_CLS[t]}`}>
      <Icon size={18} aria-hidden className={`mt-[1px] shrink-0 ${{ ok: "text-ok", warn: "text-warn", bad: "text-bad", info: "text-info" }[t]}`} />
      <div className="min-w-0 flex-1">
        {title && <div className="font-semibold">{title}</div>}
        {children && <div className="text-ink-soft">{children}</div>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}

export function Empty({ title, children, body, action }: { title: string; children?: ReactNode; body?: ReactNode; action?: ReactNode }) {
  children = children ?? body;
  return (
    <div className="px-4 py-10 text-center">
      <div className="font-semibold">{title}</div>
      {children && <p className="mt-1 text-ink-muted">{children}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}

export function KV({ items, cols = 3 }: { items: [ReactNode, ReactNode][]; cols?: 2 | 3 | 4 }) {
  const grid = { 2: "sm:grid-cols-2", 3: "sm:grid-cols-2 lg:grid-cols-3", 4: "sm:grid-cols-2 lg:grid-cols-4" }[cols];
  return (
    <dl className={`grid grid-cols-1 gap-x-6 gap-y-3 ${grid}`}>
      {items.map(([k, v], i) => (
        <div key={i} className="min-w-0">
          <dt className="text-[12px] text-ink-muted">{k}</dt>
          <dd className="break-words">{v === null || v === undefined || v === "" ? <span className="text-ink-muted">Not set</span> : v}</dd>
        </div>
      ))}
    </dl>
  );
}

export type TabDef = { key: string; label: string; count?: number };
export function Tabs({ tabs, active, onChange }: { tabs: TabDef[]; active: string; onChange: (k: string) => void }) {
  const id = useId();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, i: number) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const n = (i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    refs.current[n]?.focus();
    onChange(tabs[n].key);
  };
  return (
    <div role="tablist" aria-label="Sections" className="mb-4 flex gap-4 overflow-x-auto border-b border-line">
      {tabs.map((t, i) => {
        const on = t.key === active;
        return (
          <button
            key={t.key}
            ref={(el) => (refs.current[i] = el)}
            id={`${id}-${t.key}`}
            role="tab"
            type="button"
            aria-selected={on}
            tabIndex={on ? 0 : -1}
            onKeyDown={(e) => onKey(e, i)}
            onClick={() => onChange(t.key)}
            className={`-mb-px flex items-center gap-2 whitespace-nowrap border-b-2 px-1 py-2 font-medium ${
              on ? "border-brand-600 text-brand-700" : "border-transparent text-ink-muted hover:text-ink"
            }`}
          >
            {t.label}
            {t.count !== undefined && <span className="rounded-full bg-surface-sunken px-2 text-[12px] text-ink-soft">{t.count}</span>}
          </button>
        );
      })}
    </div>
  );
}

export function Skeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2 p-4" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="skeleton h-5" style={{ width: `${90 - (i % 3) * 12}%` }} />
      ))}
    </div>
  );
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const e = error as { message?: string; correlationId?: string };
  return (
    <Alert tone="bad" title="This could not be loaded." action={onRetry && <button className="btn btn-sm" onClick={onRetry}>Try again</button>}>
      {e?.message || "Something went wrong."}
      {e?.correlationId && <span className="ml-1 font-mono text-[12px]">Reference {e.correlationId.slice(0, 8)}</span>}
    </Alert>
  );
}

export function Stack({ children, gap = 4 }: { children: ReactNode; gap?: 3 | 4 | 6 }) {
  return <div className={gap === 3 ? "space-y-3" : gap === 6 ? "space-y-6" : "space-y-4"}>{children}</div>;
}
