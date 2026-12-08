import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, get, onSessionEnded, post, refreshSession, setAccessToken } from "../api/client";

export type NavItem = { key: string; label: string; path: string };
export type NavGroup = { group: string; icon: string; items: NavItem[] };
export type Me = {
  user: { id: string; login_id: string; first_name: string; last_name: string; email: string; realm: "client" | "bank"; preferences: Record<string, any> };
  realm: "client" | "bank";
  permissions: string[];
  nav: NavGroup[];
  routes: Record<string, { any: string[]; label: string }>;
  services: string[];
  company: { id: string; name: string; code: string } | null;
  companies: { id: string; name: string; code: string }[];
  view_as: { company_id: string; reason: string } | null;
  ai_enabled: boolean;
  env: string;
  idle_timeout_seconds: number;
  banners: { id?: string; message: string; tone?: string }[];
  bank: { name: string; short_name: string };
};

type Ctx = {
  me: Me | null;
  loading: boolean;
  ended: { code: string; message: string } | null;
  has: (perm: string) => boolean;
  hasAny: (perms: string[]) => boolean;
  completeSignIn: (accessToken: string) => Promise<Me | null>;
  reload: () => Promise<Me | null>;
  signOut: (message?: string) => Promise<void>;
  clearEnded: () => void;
};

const AuthCtx = createContext<Ctx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const [ended, setEnded] = useState<{ code: string; message: string } | null>(null);

  const reload = useCallback(async () => {
    try {
      const m = await get<Me>("/me/entitlements");
      setMe(m);
      return m;
    } catch {
      setMe(null);
      return null;
    }
  }, []);

  // On first load try to resume the session from the refresh cookie.
  useEffect(() => {
    (async () => {
      if (await refreshSession().catch(() => false)) await reload();
      setLoading(false);
    })();
  }, [reload]);

  useEffect(
    () =>
      onSessionEnded((reason) => {
        setAccessToken(null);
        setMe(null);
        qc.clear();
        if (reason) setEnded(reason);
      }),
    [qc],
  );

  const completeSignIn = useCallback(
    async (token: string) => {
      setAccessToken(token);
      setEnded(null);
      return reload();
    },
    [reload],
  );

  const signOut = useCallback(
    async (message?: string) => {
      try {
        await api("/auth/logout", { method: "POST", body: {} });
      } catch {
        /* already signed out */
      }
      setAccessToken(null);
      setMe(null);
      qc.clear();
      setEnded(message ? { code: "signed_out", message } : null);
    },
    [qc],
  );

  const value = useMemo<Ctx>(() => {
    const perms = new Set(me?.permissions || []);
    return {
      me,
      loading,
      ended,
      has: (p) => perms.has(p),
      hasAny: (ps) => ps.length === 0 || ps.some((p) => perms.has(p)),
      completeSignIn,
      reload,
      signOut,
      clearEnded: () => setEnded(null),
    };
  }, [me, loading, ended, completeSignIn, reload, signOut]);

  return <AuthCtx.Provider value={value}>{children}</AuthCtx.Provider>;
}

export function useAuth() {
  const c = useContext(AuthCtx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}

/** Keep the server-side idle clock in step with real activity (ping at most once a minute while active). */
export function useActivityPing(enabled: boolean) {
  useEffect(() => {
    if (!enabled) return;
    let last = 0;
    const onAct = () => {
      const now = Date.now();
      if (now - last > 60_000) {
        last = now;
        post("/auth/ping").catch(() => undefined);
      }
    };
    const evs = ["mousedown", "keydown", "scroll", "touchstart"];
    evs.forEach((e) => window.addEventListener(e, onAct, { passive: true }));
    return () => evs.forEach((e) => window.removeEventListener(e, onAct));
  }, [enabled]);
}
