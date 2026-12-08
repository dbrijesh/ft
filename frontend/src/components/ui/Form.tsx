import { cloneElement, isValidElement, useId, type ReactElement, type ReactNode } from "react";
import { ApiError, type FieldError } from "@/lib/api/client";
import { toMinor } from "@/lib/format";

/** Label above, help below, inline error with aria wiring. Pass exactly one control as the child. */
export function Field({ label, help, error, required, children, className = "" }: {
  label: string; help?: ReactNode; error?: string; required?: boolean; children: ReactElement; className?: string;
}) {
  const id = useId();
  const control = isValidElement(children)
    ? cloneElement(children as ReactElement<any>, {
        id: (children.props as any).id || id,
        "aria-invalid": error ? true : undefined,
        "aria-describedby": [help ? `${id}-help` : "", error ? `${id}-err` : ""].filter(Boolean).join(" ") || undefined,
        "aria-required": required || undefined,
      })
    : children;
  return (
    <div className={className}>
      <label htmlFor={(children.props as any).id || id} className="label">
        {label}
        {required && <span className="text-bad" aria-hidden> *</span>}
      </label>
      {control}
      {help && !error && <div id={`${id}-help`} className="help">{help}</div>}
      {error && <div id={`${id}-err`} className="error-text">{error}</div>}
    </div>
  );
}

export function Select({ options, placeholder, ...rest }: React.SelectHTMLAttributes<HTMLSelectElement> & {
  options: { value: string; label: string }[]; placeholder?: string;
}) {
  return (
    <select className="input" {...rest}>
      {placeholder !== undefined && <option value="">{placeholder}</option>}
      {options.map((o) => (
        <option key={o.value} value={o.value}>{o.label}</option>
      ))}
    </select>
  );
}

/** Money input: user types major units, value in minor units. */
export function MoneyInput({ value, onChange, currency = "USD", ...rest }: {
  value: number | null; onChange: (minor: number | null, raw: string) => void; currency?: string;
} & Omit<React.InputHTMLAttributes<HTMLInputElement>, "value" | "onChange">) {
  return (
    <div className="relative">
      <input
        className="input num pr-14 text-right"
        inputMode="decimal"
        defaultValue={value !== null && value !== undefined ? (value / 100).toFixed(2) : ""}
        onChange={(e) => onChange(toMinor(e.target.value), e.target.value)}
        {...rest}
      />
      <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-[12px] text-ink-muted">{currency}</span>
    </div>
  );
}

export function Checkbox({ label, checked, onChange, help, disabled }: { label: ReactNode; checked: boolean; onChange: (v: boolean) => void; help?: ReactNode; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="flex items-start gap-2">
      <input id={id} type="checkbox" className="mt-[3px] h-4 w-4 accent-[var(--brand-600)]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <label htmlFor={id} className={disabled ? "text-ink-muted" : undefined}>
        {label}
        {help && <div className="help">{help}</div>}
      </label>
    </div>
  );
}

/** Map API field errors to a {field: message} object for forms. */
export function fieldErrors(e: unknown): Record<string, string> {
  if (!(e instanceof ApiError)) return {};
  const out: Record<string, string> = {};
  e.fieldErrors.forEach((f: FieldError) => {
    if (!out[f.field]) out[f.field] = f.message;
  });
  return out;
}

export function FormFooter({ children }: { children: ReactNode }) {
  return <div className="sticky bottom-0 z-10 -mx-4 mt-6 flex justify-end gap-2 border-t border-line bg-white/95 px-4 py-3 backdrop-blur sm:-mx-6 sm:px-6">{children}</div>;
}
