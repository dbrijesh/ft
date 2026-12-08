export function money(minor: number | null | undefined, currency = "USD", opts: { sign?: boolean } = {}) {
  if (minor === null || minor === undefined || Number.isNaN(minor)) return "";
  const v = Math.abs(minor) / 100;
  const s = v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const neg = minor < 0 ? "-" : opts.sign && minor > 0 ? "+" : "";
  return `${neg}${s} ${currency}`;
}

export function toMinor(input: string): number | null {
  const clean = input.replace(/[,\s$]/g, "");
  if (!/^-?\d+(\.\d{0,2})?$/.test(clean)) return null;
  return Math.round(parseFloat(clean) * 100);
}

const pad = (n: number) => String(n).padStart(2, "0");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Server datetimes are naive UTC; show them in the browser's time. */
export function parseServer(v: string | null | undefined): Date | null {
  if (!v) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(v)) {
    const [y, m, d] = v.split("-").map(Number);
    return new Date(y, m - 1, d);
  }
  return new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(v) ? v : v + "Z");
}

export function date(v: string | null | undefined) {
  const d = parseServer(v);
  return d ? `${pad(d.getDate())} ${MONTHS[d.getMonth()]} ${d.getFullYear()}` : "";
}

export function dateTime(v: string | null | undefined) {
  const d = parseServer(v);
  return d ? `${date(v)} ${pad(d.getHours())}:${pad(d.getMinutes())}` : "";
}

export function relative(v: string | null | undefined) {
  const d = parseServer(v);
  if (!d) return "";
  const s = Math.round((Date.now() - d.getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return dateTime(v);
}

export function bytes(n: number | null | undefined) {
  if (n === null || n === undefined) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

export function humanize(s: string | null | undefined) {
  if (!s) return "";
  const t = s.replace(/[_.]/g, " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** DESIGN.md section 2: status to tone. */
const TONES: Record<string, string> = {
  completed: "ok", acknowledged: "ok", approved: "ok", active: "ok", paid: "ok", posted: "ok", low: "ok", delivered: "ok", published: "ok",
  settled: "ok", success: "ok", accepted: "ok", downloaded: "ok", clean: "ok", ok: "ok", verified: "ok",
  pending_approval: "warn", on_hold: "warn", held: "warn", suspended: "warn", medium: "warn", reversed: "warn", review: "warn", pending: "warn",
  retrying: "warn", needs_profile: "warn", ambiguous: "warn", invited: "warn", warning: "warn", duplicate: "warn",
  rejected: "bad", failed: "bad", returned: "bad", locked: "bad", high: "bad", critical: "bad", blocked: "bad", error: "bad", infected: "bad",
  expired_unpaid: "bad", exception: "bad", unsuccessful: "bad", mismatch: "bad", unmatched: "warn", backout: "bad", accepted_with_errors: "warn", explained: "ok", match: "ok", live: "ok",
  transmitted: "info", scheduled: "info", screening: "info", running: "info", float: "info", released: "info", queued: "info", routed: "info", decrypted: "info", mapped: "info", validated: "info", in_flight: "info", stalled: "warn", mapping: "info", scanned: "info",
  processing: "info", new: "info", in_progress: "info", sent: "info",
  draft: "neutral", cancelled: "neutral", expired: "neutral", memo: "neutral", retired: "neutral", superseded: "neutral",
  closed: "neutral", voided: "neutral", void: "neutral",
};
export function tone(status: string | null | undefined): string {
  return TONES[(status || "").toLowerCase()] || "neutral";
}
