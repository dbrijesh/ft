import { useEffect, useState } from "react";
import { Eye } from "lucide-react";
import { money } from "@/lib/format";
import { post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";

/** Right-aligned, tabular; debits in red with a minus (user preference can turn the red off); screen readers hear "debit". */
export function Money({ minor, currency = "USD", debit, className = "" }: { minor: number | null | undefined; currency?: string; debit?: boolean; className?: string }) {
  const { me } = useAuth();
  const redOff = me?.user.preferences?.debits_red === false;
  if (minor === null || minor === undefined) return <span className="text-ink-muted">-</span>;
  const isDebit = debit ?? minor < 0;
  const v = isDebit && minor > 0 ? -minor : minor;
  return (
    <span className={`num whitespace-nowrap ${isDebit && !redOff ? "text-bad" : ""} ${className}`}>
      {isDebit && <span className="sr-only">debit </span>}
      {money(v, currency)}
    </span>
  );
}

/** Masked account number with an entitled, audited 30-second reveal. */
export function MaskedAccount({ mask, revealPath }: { mask: string; revealPath?: string }) {
  const { has } = useAuth();
  const [full, setFull] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!full) return;
    const t = setTimeout(() => setFull(null), 30_000);
    return () => clearTimeout(t);
  }, [full]);
  const can = revealPath && has("account.number.reveal");
  return (
    <span className="inline-flex items-center gap-1 font-mono">
      {full || mask}
      {can && !full && (
        <button
          type="button"
          className="btn btn-ghost btn-sm !min-h-0 !px-1"
          aria-label="Show full number for 30 seconds"
          onClick={async () => {
            try {
              const r = await post<{ value: string }>(revealPath!);
              setFull(r.value);
            } catch (e: any) {
              setErr(e.message);
            }
          }}
        >
          <Eye size={14} aria-hidden />
        </button>
      )}
      {err && <span className="text-[12px] text-bad">{err}</span>}
    </span>
  );
}
