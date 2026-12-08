import { useEffect } from "react";
import { reloadIfOutdated } from "@/lib/version";
import type { ReactNode } from "react";
import { Link, matchPath, useLocation } from "react-router-dom";
import { ShieldX } from "lucide-react";
import { useAuth } from "@/lib/auth/AuthContext";

/** Route guard from the server's route map (path -> any-of permissions). Unknown paths fall through to their nearest parent. */
export function Guard({ any, children }: { any?: string[]; children: ReactNode }) {
  const { me, hasAny } = useAuth();
  const loc = useLocation();
  let need = any;
  if (!need && me) {
    const entry = Object.entries(me.routes)
      .filter(([p]) => matchPath({ path: p, end: false }, loc.pathname))
      .sort((a, b) => b[0].length - a[0].length)[0];
    need = entry?.[1].any;
  }
  if (need && !hasAny(need)) return <Forbidden />;
  return <>{children}</>;
}

export function Forbidden() {
  return (
    <div className="mx-auto mt-16 max-w-md text-center">
      <ShieldX size={40} className="mx-auto text-ink-muted" aria-hidden />
      <h1 className="mt-3">You do not have access to this page</h1>
      <p className="mt-2 text-ink-muted">Your role does not include it. If you need it for your work, ask your company administrator to change your access.</p>
      <Link to="/history" className="btn btn-primary mt-5 no-underline">Go to My history</Link>
    </div>
  );
}

export function NotFoundPage() {
  // The page may be new since this tab loaded: pick up the new build once before saying it does not exist.
  useEffect(() => { reloadIfOutdated(); }, []);
  return (
    <div className="mx-auto mt-16 max-w-md text-center">
      <h1>Page not found</h1>
      <p className="mt-2 text-ink-muted">The link may be old or mistyped. Use the menu to find what you need.</p>
      <Link to="/history" className="btn btn-primary mt-5 no-underline">Go to My history</Link>
    </div>
  );
}
