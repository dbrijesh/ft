/* API client: bearer access token in memory, refresh via the httpOnly cookie plus the readable CSRF cookie.
   Every error is the standard envelope { error: { code, message, field_errors, correlation_id } }. */

export type FieldError = { field: string; message: string };
export class ApiError extends Error {
  status: number;
  code: string;
  fieldErrors: FieldError[];
  correlationId?: string;
  extra: Record<string, unknown>;
  constructor(status: number, body: any) {
    const e = body?.error ?? {};
    super(e.message || `Request failed (${status}).`);
    this.status = status;
    this.code = e.code || "error";
    this.fieldErrors = e.field_errors || [];
    this.correlationId = e.correlation_id;
    const { code: _c, message: _m, field_errors: _f, correlation_id: _i, ...rest } = e;
    this.extra = rest;
  }
}

let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;
type Listener = (reason: { code: string; message: string } | null) => void;
const sessionListeners = new Set<Listener>();

export function setAccessToken(t: string | null) {
  accessToken = t;
}
export function onSessionEnded(fn: Listener) {
  sessionListeners.add(fn);
  return () => {
    sessionListeners.delete(fn);
  };
}
function readCookie(name: string): string | null {
  const m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
  return m ? decodeURIComponent(m[1]) : null;
}
export function csrfToken() {
  return readCookie("th_csrf");
}

export async function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = (async () => {
      const csrf = csrfToken();
      if (!csrf) return false;
      const r = await fetch("/api/auth/refresh", { method: "POST", credentials: "include", headers: { "X-CSRF-Token": csrf } });
      if (!r.ok) {
        const body = await r.json().catch(() => ({}));
        accessToken = null;
        sessionListeners.forEach((fn) => fn({ code: body?.error?.code || "session_ended", message: body?.error?.message || "Sign in to continue." }));
        return false;
      }
      const body = await r.json();
      accessToken = body.access_token;
      return true;
    })().finally(() => {
      setTimeout(() => (refreshing = null), 0);
    });
  }
  return refreshing;
}

type Opts = { method?: string; body?: unknown; form?: FormData; blob?: Blob; query?: Record<string, unknown>; headers?: Record<string, string>; raw?: boolean };

function qs(q?: Record<string, unknown>) {
  if (!q) return "";
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === "") continue;
    p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

export async function api<T = any>(path: string, opts: Opts = {}, retried = false): Promise<T> {
  const headers: Record<string, string> = { ...(opts.headers || {}) };
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  const csrf = csrfToken();
  if (csrf) headers["X-CSRF-Token"] = csrf;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.blob) {
    headers["Content-Type"] = "application/octet-stream";
    body = opts.blob;
  }
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const r = await fetch(`/api${path}${qs(opts.query)}`, { method: opts.method || (body ? "POST" : "GET"), headers, body, credentials: "include" });
  if (r.status === 401 && !retried && !path.startsWith("/auth/")) {
    const b = await r.clone().json().catch(() => ({}));
    const code = b?.error?.code;
    if (code === "session_expired" || code === "session_ended") {
      sessionListeners.forEach((fn) => fn({ code, message: b.error.message }));
      throw new ApiError(401, b);
    }
    if (await refreshSession()) return api<T>(path, opts, true);
    throw new ApiError(401, b);
  }
  if (!r.ok) throw new ApiError(r.status, await r.json().catch(() => ({ error: { message: r.statusText } })));
  if (opts.raw) return r as unknown as T;
  const ct = r.headers.get("content-type") || "";
  return (ct.includes("application/json") ? r.json() : r.blob()) as Promise<T>;
}

export const get = <T = any>(path: string, query?: Record<string, unknown>) => api<T>(path, { query });
export const post = <T = any>(path: string, body?: unknown, headers?: Record<string, string>) => api<T>(path, { method: "POST", body: body ?? {}, headers });
export const put = <T = any>(path: string, body?: unknown) => api<T>(path, { method: "PUT", body });
export const patch = <T = any>(path: string, body?: unknown) => api<T>(path, { method: "PATCH", body });
export const del = <T = any>(path: string) => api<T>(path, { method: "DELETE" });
export const upload = <T = any>(path: string, form: FormData) => api<T>(path, { method: "POST", form });

/** Download a file from an endpoint (GET or POST) and save it with the server's file name. */
export async function download(path: string, method: "GET" | "POST" = "GET", fallbackName = "download") {
  const r = await api<Response>(path, { method, raw: true });
  const cd = r.headers.get("content-disposition") || "";
  const m = cd.match(/filename="?([^";]+)"?/);
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = m ? m[1] : fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Idempotency key for money-moving POSTs. */
export function newIdempotencyKey() {
  return crypto.randomUUID();
}
